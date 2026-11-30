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
        self.title("Monitor NOC | 0.4")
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
        tk.Label(header,text="Inventário e diagnóstico de conectividade  |  VPN / DDNS",fg="#b9d0e9",bg="#14263d").pack(anchor="w")
        bar=ttk.Frame(self,padding=8); bar.pack(fill="x")
        for label,command in [("Importar unidades",self.import_file),("Cadastrar NVR",self.add_nvr),("Descobrir câmeras",self.discover),("Testar selecionada",lambda:self.test(False)),("Testar todas",lambda:self.test(True)),("Histórico",self.history),("Exportar TXT",self.export),("Copiar",self.copy)]:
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

    def test(self,all_units):
        if all_units:
            with core.db() as c: units=c.execute("SELECT * FROM units ORDER BY name").fetchall()
        else:
            u=self.selected()
            if not u: return
            units=[u]
        if not units: return
        def work():
            for i,u in enumerate(units,1):
                try: self.events.put(("line",core.check_unit(u)))
                except Exception as e: self.events.put(("line",f"{u['id']} | ERRO: {type(e).__name__}"))
                self.events.put(("progress",i))
        self.start(work,len(units))

    def discover(self):
        u=self.selected()
        if not u: return
        with core.db() as c: rows=c.execute("SELECT * FROM nvrs WHERE unit=? ORDER BY id",(u["id"],)).fetchall()
        if not rows:
            messagebox.showinfo("Descoberta","Cadastre o NVR primeiro."); return
        options={f"{r['label']} | {route} | {r[key]}":(r,r[key]) for r in rows for route,key in [("VPN","private_url"),("DDNS","public_url")] if r[key]}
        win=tk.Toplevel(self); win.title("Consultar inventário do NVR"); win.transient(self); win.grab_set()
        ttk.Label(win,text="Escolha um endpoint autorizado:").pack(padx=15,pady=8)
        choice=ttk.Combobox(win,values=list(options),state="readonly",width=75); choice.pack(padx=15); choice.current(0)
        ttk.Label(win,text="Usuário de consulta").pack(pady=(10,0)); user=ttk.Entry(win,width=40); user.pack(); user.insert(0,self.session_user)
        ttk.Label(win,text="Senha (somente em memória)").pack(pady=(10,0)); pwd=ttk.Entry(win,width=40,show="*"); pwd.pack(); pwd.insert(0,self.session_password)
        allow_http=tk.BooleanVar(value=False)
        ttk.Checkbutton(win,text="Permitir HTTP se HTTPS indisponível (rede confiável)",variable=allow_http).pack(pady=8)
        def go():
            n,url=options[choice.get()]; username=user.get(); password=pwd.get()
            if not username or not password: return
            http_ok=allow_http.get()
            if http_ok and not messagebox.askyesno("HTTP","HTTP não protege o conteúdo da sessão. Continuar apenas em rede confiável?",parent=win): return
            self.session_user=username
            self.session_password=password
            win.destroy()
            def work():
                try:
                    actual=discovery.resolve_protocol(url,http_ok)
                    status,cams=discovery.discover(actual,u["model"],username,password)
                    details=[]
                    if status.startswith("INVENTARIO OBTIDO"):
                        family=status.split(" | ",1)[1]
                        try:
                            states,note=discovery.query_status(actual,family,username,password)
                            details=[note]+[f"CANAL {k} | {v}" for k,v in states.items()]
                            if states:
                                details.append(f"Total retornado: {len(states)} | Online: {sum(v=='ONLINE' for v in states.values())} | Offline: {sum(v=='OFFLINE' for v in states.values())} | Indeterminado: {sum(v=='INDETERMINADO' for v in states.values())}")
                        except Exception as e:
                            details=["STATUS INDISPONIVEL: "+type(e).__name__]
                    else:
                        details=["STATUS INDETERMINADO: inventário não confirmado"]
                    status=actual+"\n"+status+"\n"+"\n".join(details)
                    if cams:
                        with core.db() as c:
                            for channel,name,ip in cams:
                                c.execute("INSERT INTO cameras VALUES(?,?,?,?) ON CONFLICT(nvr,channel) DO UPDATE SET name=excluded.name,ip=excluded.ip",(n["id"],channel,name,ip))
                    self.events.put(("line",f"===== {u['id']} / {n['label']} =====\n{status}\n"+ "\n".join(f"{name} | {ip} | {channel}" for channel,name,ip in cams)))
                except Exception as e: self.events.put(("line","ERRO DE CONSULTA: "+type(e).__name__))
                self.events.put(("progress",1))
            self.start(work,1)
        ttk.Button(win,text="Consultar somente leitura",command=go).pack(pady=15)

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
