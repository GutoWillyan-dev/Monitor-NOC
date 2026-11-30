"""Read-only inventory for an explicitly selected and confirmed NVR."""
import ipaddress
import re
import xml.etree.ElementTree as ET
import requests
from requests.auth import HTTPDigestAuth
from urllib.parse import urlsplit

CGI = "/cgi-bin/configManager.cgi?action=getConfig&name=RemoteDevice"
ISAPI = "/ISAPI/ContentMgmt/InputProxy/channels"

def valid_ip(value):
    try:
        return str(ipaddress.ip_address(value.strip()))
    except (ValueError, AttributeError):
        return None

def parse_cgi(body):
    records = {}
    for line in body.splitlines():
        m = re.fullmatch(r"table\.RemoteDevice\[(\d+)\]\.(.+?)=(.*)", line.strip())
        if m:
            idx, key, value = m.groups()
            # Never retain passwords or other configuration fields.
            if key in ("Address", "IPAddress", "IP", "Name", "DeviceName", "Enable", "Channel", "VideoInputChannel"):
                records.setdefault(idx, {})[key] = value.strip()
    result = []
    for idx, row in records.items():
        ip = valid_ip(row.get("Address") or row.get("IPAddress") or row.get("IP"))
        if not ip or row.get("Enable","").lower() in ("false","0"):
            continue
        # Index is not necessarily the actual logical video channel.
        channel = "remote:" + idx
        result.append((channel, row.get("Name") or row.get("DeviceName") or "CAM-REG-"+idx, ip))
    return result

def parse_isapi(body):
    root = ET.fromstring(body)
    def tag(e): return e.tag.rsplit("}",1)[-1]
    if tag(root) not in ("InputProxyChannelList","InputProxyChannel"):
        return []
    result = []
    for node in root.iter():
        if tag(node) != "InputProxyChannel":
            continue
        channel = next((e.text for e in node if tag(e)=="id"), None)
        name = next((e.text for e in node if tag(e)=="name"), None)
        ip = next((valid_ip(e.text) for e in node.iter() if tag(e) in ("ipAddress","ipv6Address") and valid_ip(e.text)), None)
        if channel and ip:
            result.append((channel, name or "CAM"+channel, ip))
    return result

def discover(url, model, user, password):
    """One selected host, stop on auth rejection; TLS verification stays enabled."""
    model = model.upper()
    candidates = [(CGI,parse_cgi,"CGI Dahua/Intelbras"),(ISAPI,parse_isapi,"Hikvision ISAPI")]
    if model.startswith(("DS-","IDS-")):
        candidates.reverse()
    with requests.Session() as s:
        s.trust_env = False
        auth = HTTPDigestAuth(user,password)
        for path, parser, family in candidates:
            with s.get(url.rstrip("/") + path, auth=auth, timeout=(4,8), allow_redirects=False, stream=True) as r:
                if r.status_code == 401:
                    return "AUTENTICACAO REJEITADA OU METODO INCOMPATIVEL (401)", []
                if r.status_code == 403:
                    return "ACESSO NEGADO (403)", []
                if r.status_code != 200:
                    continue
                raw = bytearray()
                for chunk in r.iter_content(16384):
                    raw.extend(chunk)
                    if len(raw)>2_000_000:
                        return "RESPOSTA EXCEDE LIMITE", []
                try:
                    rows = parser(raw.decode("utf-8",errors="replace"))
                except (ET.ParseError, ValueError):
                    continue
                if rows:
                    return "INVENTARIO OBTIDO | "+family, rows
    return "API NAO IDENTIFICADA OU SEM CANAIS COMPATIVEIS", []


def parse_channel_status(body, family):
    """Only explicit device-reported states; missing/unknown never means offline."""
    states = {}
    if family == "Hikvision ISAPI":
        root = ET.fromstring(body)
        for node in root.iter():
            if node.tag.rsplit("}",1)[-1] != "InputProxyChannelStatus":
                continue
            fields = {e.tag.rsplit("}",1)[-1]: (e.text or "").strip() for e in node.iter()}
            key = fields.get("id")
            value = fields.get("online","").lower()
            if key:
                states[key] = {"true":"ONLINE","false":"OFFLINE"}.get(value,"INDETERMINADO")
    else:
        for line in body.splitlines():
            m = re.fullmatch(r"(?:table\.)?states\[(\d+)\]\.connectionState=(.*)",line.strip(),re.I)
            if m:
                idx,value=m.groups()
                states[str(int(idx)+1)] = {"connected":"ONLINE","unconnected":"OFFLINE","disconnected":"OFFLINE"}.get(value.strip().lower(),"INDETERMINADO")
    return states

def query_status(url, family, user, password):
    path = "/ISAPI/ContentMgmt/InputProxy/channels/status" if family == "Hikvision ISAPI" else "/cgi-bin/devVideoInput.cgi?action=getChannelState"
    with requests.Session() as s:
        s.trust_env=False
        with s.get(url.rstrip("/") + path,auth=HTTPDigestAuth(user,password),timeout=(4,8),allow_redirects=False,stream=True) as r:
            if r.status_code != 200:
                return {}, "STATUS INDISPONIVEL (HTTP "+str(r.status_code)+")"
            raw=bytearray()
            for chunk in r.iter_content(16384):
                raw.extend(chunk)
                if len(raw)>1000000:
                    return {}, "RESPOSTA EXCEDE LIMITE"
            try:
                states=parse_channel_status(raw.decode("utf-8",errors="replace"),family)
            except (ET.ParseError,ValueError):
                states={}
            return states, "STATUS INFORMADO PELO NVR" if states else "STATUS NAO SUPORTADO OU RESPOSTA NAO RECONHECIDA"

def resolve_protocol(value, allow_http=False):
    """Probe without credentials, then authenticate only on the selected protocol."""
    from core import endpoint
    explicit = value.split("://",1)[0].lower() if "://" in value else ""
    host,port=endpoint(value)
    host = "["+host+"]" if ":" in host else host
    schemes=(explicit,) if explicit in ("http","https") else (("https","http") if allow_http else ("https",))
    with requests.Session() as s:
        s.trust_env=False
        for scheme in schemes:
            url=f"{scheme}://{host}:{port}"
            try:
                with s.get(url,timeout=(3,4),allow_redirects=False,stream=True) as response:
                    return url
            except requests.exceptions.SSLError:
                # Never bypass certificate validation or downgrade a TLS certificate error.
                raise
            except requests.exceptions.RequestException:
                continue
    raise ConnectionError("Nenhum protocolo permitido respondeu")


def status_only(value, model, user, password, allow_http):
    """Read channel state directly, without requiring inventory or ping."""
    import json
    url = resolve_protocol(value, allow_http)
    candidates = [
        ("Dahua/Intelbras CGI", "/cgi-bin/devVideoInput.cgi?action=getChannelState"),
        ("Dahua/Intelbras CGI", "/cgi-bin/api/LogicDeviceManager/getCameraState"),
        ("Hikvision ISAPI", "/ISAPI/ContentMgmt/InputProxy/channels/status"),
    ]
    if model.upper().startswith(("DS-","IDS-")):
        candidates = candidates[2:] + candidates[:2]
    notes = []
    with requests.Session() as s:
        s.trust_env = False
        auth = HTTPDigestAuth(user,password)
        for family,path in candidates:
            with s.get(url+path,auth=auth,timeout=(4,8),allow_redirects=False,stream=True) as response:
                code=response.status_code
                notes.append(f"{family} | HTTP {code}")
                if code in (401,403):
                    return url,{},notes+["AUTENTICACAO REJEITADA OU ACESSO NEGADO"]
                if code != 200:
                    continue
                raw=bytearray()
                for chunk in response.iter_content(16384):
                    raw.extend(chunk)
                    if len(raw)>1000000:
                        return url,{},notes+["RESPOSTA EXCEDE LIMITE"]
                body=raw.decode("utf-8",errors="replace")
                try:
                    states=parse_channel_status(body,family)
                except (ET.ParseError,ValueError):
                    states={}
                if family != "Hikvision ISAPI":
                    try:
                        obj=json.loads(body)
                        rows=obj.get("states",obj.get("params",{}).get("states",[]))
                        if isinstance(rows,list):
                            for row in rows:
                                if not isinstance(row,dict): continue
                                channel=row.get("channel")
                                if channel is None: continue
                                state=str(row.get("connectionState","")).lower()
                                states[str(channel)]={"connected":"ONLINE","unconnected":"OFFLINE","disconnected":"OFFLINE"}.get(state,"INDETERMINADO")
                    except (ValueError,TypeError,AttributeError):
                        pass
                if states:
                    return url,states,notes
    return url,{},notes+["API DE STATUS INDISPONIVEL OU RESPOSTA NAO RECONHECIDA"]
