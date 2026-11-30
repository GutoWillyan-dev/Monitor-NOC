import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import threading
import queue
from pathlib import Path
from urllib.parse import urlsplit
import core
import discovery

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Monitor NOC | 0.6")
        self.geometry("1160x760")
        self.minsize(850,560)
        self.configure(bg="#eef2f7")
        self.events=queue.Queue()
        self.busy=False
        self.buttons=[]
        self.session_user=""
        self.session_password=""
        style=ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview",rowheight=28)
        style.configure("TButton",padding=7)
        header=tk.Frame(self,bg="#14263d",padx=18,pady=15)
        header.pack(fill="x")
        tk.Label(header,text="MONITOR NOC",font=("Segoe UI",20,"bold"),fg="white",bg="#14263d").pack(anchor="w")
        tk.Label(header,text="Conectividade LAN / VPN e canais via DDNS",fg="#b9d0e9",bg="#14263d").pack(anchor="w")
        bar=ttk.Frame(self,padding=8); bar.pack(fill="x")
        for label,command in [("Importar unidades",self.import_file),("Cadastrar NVR",self.add_nvr),("Equipamentos LAN",self.edit_inventory),("Credenciais",self.configure_credentials),("Testar selecionada",lambda:self.test(False)),("Histórico",self.history),("Exportar TXT",self.export),("Copiar",self.copy)]:
            b=ttk.Button(bar,text=label,command=command); b.pack(side="left",padx=2); self.buttons.append(b)
        searchbar=ttk.Frame(self,padding=(10,0,10,8)); searchbar.pack(fill="x")
        ttk.Label(searchbar,text="Buscar unidade:").pack(side="left")
        self.search=tk.StringVar()
        ttk.Entry(searchbar,textvariable=self.search,width=35).pack(side="left",padx=8)
        self.search.trace_add("write",lambda *_:self.refresh())
        self.summary=tk.StringVar()
        ttk.Label(searchbar,textvariable=self.summary).pack(side="right")
        pane=ttk.Panedwindow(self,orient="vertical"); pane.pack(fill="both",expand=True,padx=10)
        top=ttk.Frame(pane); pane.add(top,weight=2)
        cols=("sigla","nome","ddns","modelo","nvrs","status")
        self.tree=ttk.Treeview(top,columns=cols,show="headings",selectmode="browse")
        for k,title,w in zip(cols,("Sigla","Unidade","DDNS","Modelo informado","NVRs","Último teste"),(75,220,220,175,65,140)):
            self.tree.heading(k,text=title); self.tree.column(k,width=w,minwidth=50)
        scroll=ttk.Scrollbar(top,command=self.tree.yview); self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y"); self.tree.pack(fill="both",expand=True)
        self.tree.bind("<<TreeviewSelect>>",self.show_nvrs)
        bottom=ttk.Frame(pane); pane.add(bottom,weight=3)
        self.nvr_info=tk.StringVar(value="Selecione uma unidade.")
        ttk.Label(bottom,textvariable=self.nvr_info,wraplength=1000).pack(anchor="w",pady=5)
        self.output=tk.Text(bottom,bg="#101e30",fg="#edf4ff",font=("Consolas",10),wrap="word",height=15,state="disabled")
        sb=ttk.Scrollbar(bottom,command=self.output.yview); self.output.configure(yscrollcommand=sb.set)
        sb.pack(side="right",fill="y"); self.output.pack(fill="both",expand=True)
        for tag,fg in [("ok","#78e3a1"),("bad","#ff8b8b"),("warn","#ffd37b"),("head","#79d8ff")]:
            self.output.tag_config(tag,foreground=fg)
        foot=ttk.Frame(self,padding=8); foot.pack(fill="x")
        self.status=tk.StringVar(value="Pronto")
        ttk.Label(foot,textvariable=self.status).pack(side="left")
        self.progress=ttk.Progressbar(foot,length=240,mode="determinate"); self.progress.pack(side="right")
        added=core.seed_default_nvrs()
        self.refresh()
        if added: self.status.set(f"{added} NVRs cadastrados automaticamente via DDNS:9090.")
        self.after(100,self.poll)

    def selected(self):
        sel=self.tree.selection()
        if not sel:
            messagebox.showinfo("Monitor NOC","Selecione uma unidade."); return None
        with core.db() as c:
            return c.execute("SELECT * FROM units WHERE id=?",(sel[0],)).fetchone()

    def refresh(self):
        keep=self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        q=self.search.get().casefold()
        with core.db() as c:
            rows=c.execute("""SELECT u.*, (SELECT count(*) FROM nvrs n WHERE n.unit=u.id) AS total,
                (SELECT max(time) FROM history h WHERE h.unit=u.id) AS last
                FROM units u ORDER BY u.name""").fetchall()
        for r in rows:
            if q and q not in " ".join(str(r[k] or "") for k in ("id","name","ddns","model")).casefold(): continue
            self.tree.insert("","end",iid=r["id"],values=(r["id"],r["name"],r["ddns"],r["model"],r["total"],r["last"] or "Não testada"))
        self.summary.set(f"{len(rows)} unidades | {sum(r['total'] for r in rows)} NVRs cadastrados")
        if keep and self.tree.exists(keep[0]): self.tree.selection_set(keep[0])

    def show_nvrs(self,event=None):
        sel=self.tree.selection()
        if not sel: return
        with core.db() as c:
            rows=c.execute("SELECT * FROM nvrs WHERE unit=?",(sel[0],)).fetchall()
        self.nvr_info.set(" | ".join(f"{r['label']}: {r['private_url'] or '-'} / {r['public_url'] or '-'}" for r in rows) or "NVR pendente de cadastro. DDNS/LAN da unidade não identificam a porta e IP do NVR.")

    def import_file(self):
        p=filedialog.askopenfilename(filetypes=[("Base de unidades","*.csv *.md"),("Todos","*.*")])
        if p:
            try:
                n=core.import_units(p); self.refresh(); self.status.set(f"{n} unidades importadas/atualizadas.")
            except Exception as e: messagebox.showerror("Importação",str(e))

    def add_nvr(self):
        u=self.selected()
        if not u: return
        label=simpledialog.askstring("NVR","Identificação (ex.: NVR 01)",initialvalue="NVR 01",parent=self)
        if not label or not label.strip(): return
        with core.db() as c:
            old=c.execute("SELECT * FROM nvrs WHERE unit=? AND label=?",(u["id"],label.strip())).fetchone()
        private=simpledialog.askstring("Acesso VPN","IP:porta (ex.: 10.0.0.10:9090). Vazio se não houver.",initialvalue=old["private_url"] if old else "",parent=self)
        if private is None: return
        public=simpledialog.askstring("Acesso DDNS","DDNS:porta. Vazio se não houver.",initialvalue=old["public_url"] if old else (u["ddns"]+":9090" if u["ddns"] else ""),parent=self)
        if public is None: return
        try:
            if not private.strip() and not public.strip(): raise ValueError("Informe pelo menos um acesso.")
            for value in (private,public):
                if value.strip(): core.endpoint(value.strip())
            with core.db() as c:
                c.execute("""INSERT INTO nvrs(unit,label,private_url,public_url) VALUES(?,?,?,?)
                    ON CONFLICT(unit,label) DO UPDATE SET private_url=excluded.private_url,public_url=excluded.public_url""",(u["id"],label.strip(),private.strip(),public.strip()))
            self.refresh(); self.show_nvrs(); self.status.set("NVR salvo.")
        except ValueError as e: messagebox.showerror("Cadastro",str(e))

    def append(self,text,clear=False):
        self.output.configure(state="normal")
        if clear: self.output.delete("1.0","end")
        for line in text.splitlines():
            tag="head" if line.startswith("=====") else "bad" if any(x in line for x in ("SEM RESPOSTA","SEM CONEXAO","REJEITADA","NEGADO","ERRO","| OFFLINE")) else "warn" if any(x in line for x in ("INDICIO","PENDENTE","INSTAVEL","NAO ")) else "ok" if any(x in line for x in ("ONLINE","TCP ACESSIVEL","INVENTARIO OBTIDO")) else ""
            self.output.insert("end",line+"\n",tag)
        self.output.insert("end","\n"); self.output.see("end"); self.output.configure(state="disabled")

    def start(self,work,total):
        if self.busy: return
        self.busy=True
        for b in self.buttons: b.configure(state="disabled")
        self.progress.configure(maximum=max(1,total),value=0)
        self.status.set("Verificando..."); self.append("",True)
        def run():
            try: work()
            except Exception as e: self.events.put(("line","ERRO: "+type(e).__name__))
            finally: self.events.put(("done",None))
        threading.Thread(target=run,daemon=True).start()

    def poll(self):
        while True:
            try: kind,value=self.events.get_nowait()
            except queue.Empty: break
            if kind=="line": self.append(value)
            elif kind=="progress": self.progress["value"]=value
            elif kind=="done":
                self.busy=False
                for b in self.buttons: b.configure(state="normal")
                self.status.set("Execução encerrada. Consulte os resultados.")
                self.refresh(); self.show_nvrs()
        self.after(100,self.poll)

    def configure_credentials(self):
        user=simpledialog.askstring("Credenciais locais","Usuário de consulta",initialvalue=self.session_user,parent=self)
        if not user: return False
        password=simpledialog.askstring("Credenciais locais","Senha de consulta (somente nesta sessão)",show="*",parent=self)
        if not password: return False
        self.session_user=user
        self.session_password=password
        return True

    def edit_inventory(self):
        u=self.selected()
        if not u: return
        if not u["lan"]:
            messagebox.showinfo("LAN","Unidade sem faixa LAN cadastrada."); return
        win=tk.Toplevel(self); win.title("Equipamentos LAN confirmados"); win.transient(self); win.grab_set()
        ttk.Label(win,text=f"{u['name']} | {u['lan']}\nUma linha por equipamento: NOME,IP\nOu intervalo: CAM,141-147 (somente rede /24 e IPs confirmados)").pack(padx=12,pady=8)
        field=tk.Text(win,width=65,height=16); field.pack(padx=12,pady=8)
        for row in core.get_ping_inventory(u):
            field.insert("end",f"{row['name']},{row['ip']}\n")
        def save():
            import ipaddress
            try:
                net=ipaddress.ip_network(u["lan"],strict=False)
                items=[]
                for line in field.get("1.0","end").splitlines():
                    if not line.strip(): continue
                    name,ip=map(str.strip,line.split(",",1))
                    if not name: raise ValueError("Nome vazio")
                    if "-" in ip:
                        lo,hi=map(int,ip.split("-",1))
                        if net.version!=4 or net.prefixlen!=24 or not 1<=lo<=hi<=254:
                            raise ValueError("Intervalo inválido")
                        items.extend((f"{name}{i:02}",str(net.network_address+j)) for i,j in enumerate(range(lo,hi+1),1))
                    else:
                        items.append((name,ip))
                core.save_ping_inventory(u,items)
                win.destroy(); self.status.set(f"{len(items)} equipamentos LAN salvos.")
            except ValueError as e: messagebox.showerror("Cadastro LAN",str(e),parent=win)
        ttk.Button(win,text="Salvar inventário confirmado",command=save).pack(pady=10)

    def test(self,all_units=False):
        u=self.selected()
        if not u: return
        with core.db() as c:
            rows=c.execute("SELECT * FROM nvrs WHERE unit=? ORDER BY id",(u["id"],)).fetchall()
        inventory=core.get_ping_inventory(u)
        has_public=any(n["public_url"] for n in rows)
        query_public=False
        if has_public:
            query_public=messagebox.askyesno("DDNS","Consultar também os canais do NVR pelo DDNS? Selecione Não para realizar somente os testes de rede.")
            if query_public and not (self.session_user and self.session_password):
                query_public=self.configure_credentials()
            if query_public:
                query_public=messagebox.askyesno("HTTP","Permitir consulta HTTP sem TLS neste NVR autorizado? Use apenas em rede confiável.")
        username,password=self.session_user,self.session_password
        def work():
            lines=[f"===== {u['id']} - {u['name']} ====="]
            lan_lines,lan_ok=core.ping_report(u)
            lines.extend(lan_lines)
            for n in rows:
                lines.append(f"===== {n['label']} =====")
                private_ok=None
                public_ok=None
                for key in ("private_url","public_url"):
                    if not n[key]: continue
                    host,port=core.endpoint(n[key])
                    if key=="private_url":
                        import ipaddress
                        try:
                            ip=ipaddress.ip_address(host)
                            if not u["lan"] or ip not in ipaddress.ip_network(u["lan"],strict=False):
                                raise ValueError()
                        except ValueError:
                            lines.append("VPN | NAO TESTADA: IP interno não confirmado")
                            continue
                        private_ok=core.tcp(host,port)
                        lines.append(f"VPN | {host}:{port} | "+("TCP ACESSIVEL" if private_ok else "TCP SEM CONEXAO"))
                    else:
                        public_ok=core.tcp(host,port)
                        lines.append(f"DDNS | {host}:{port} | "+("TCP ACESSIVEL" if public_ok else "TCP SEM CONEXAO"))
                if public_ok is True and (private_ok is False or lan_ok is False):
                    lines.append("INDICIO: verificar rota interna, VPN ou bloqueio ICMP/TCP.")
                if n["public_url"] and query_public and public_ok:
                    try:
                        url,states,notes=discovery.status_only(n["public_url"],u["model"],username,password,True)
                        lines.extend([url]+notes)
                        if states:
                            lines.append("===== ESTADOS INFORMADOS PELO NVR =====")
                            lines.extend(f"CANAL {k} | {v}" for k,v in states.items())
                            lines.append(f"Total retornado: {len(states)} | Online: {sum(v=='ONLINE' for v in states.values())} | Offline: {sum(v=='OFFLINE' for v in states.values())} | Indeterminados: {sum(v=='INDETERMINADO' for v in states.values())}")
                        else:
                            lines.append("STATUS INDETERMINADO | API sem estados confirmados")
                    except Exception as e:
                        lines.append("ERRO DE CONSULTA: "+type(e).__name__)
                elif n["public_url"]:
                    lines.append("ESTADO DOS CANAIS VIA DDNS NAO CONSULTADO")
            result="\n".join(lines)
            from datetime import datetime
            with core.db() as c:
                c.execute("INSERT INTO history VALUES (?,?,?)",(datetime.now().isoformat(timespec="seconds"),u["id"],result))
            self.events.put(("line",result))
            self.events.put(("progress",1))
        self.start(work,1)

    def history(self):
        u=self.selected()
        if not u: return
        with core.db() as c: rows=c.execute("SELECT * FROM history WHERE unit=? ORDER BY time DESC LIMIT 20",(u["id"],)).fetchall()
        self.append("\n\n".join(r["time"]+"\n"+r["result"] for r in rows) or "Sem histórico.",True)

    def export(self):
        p=filedialog.asksaveasfilename(defaultextension=".txt",filetypes=[("Texto","*.txt")])
        if p:
            try: Path(p).write_text(self.output.get("1.0","end-1c"),encoding="utf-8"); self.status.set("Relatório exportado.")
            except OSError as e: messagebox.showerror("Exportação",str(e))

    def copy(self):
        self.clipboard_clear(); self.clipboard_append(self.output.get("1.0","end-1c")); self.status.set("Resultado copiado.")

if __name__=="__main__":
    App().mainloop()
