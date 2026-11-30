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
