import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path
from datetime import datetime
import threading, queue
import core, discovery

class MonitorNOC(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Monitor NOC | Inventário")
        self.geometry("1180x760"); self.minsize(900,600)
        self.events=queue.Queue(); self.busy=False
        style=ttk.Style(self); style.theme_use("clam")
        style.configure("Treeview",rowheight=29); style.configure("TButton",padding=8)
        header=tk.Frame(self,bg="#14263d",padx=22,pady=17); header.pack(fill="x")
        tk.Label(header,text="MONITOR NOC",font=("Segoe UI",22,"bold"),fg="white",bg="#14263d").pack(anchor="w")
        tk.Label(header,text="Inventário de unidades • NVRs • Canais IP / DDNS / VPN",fg="#bdd1e6",bg="#14263d").pack(anchor="w")
        bar=ttk.Frame(self,padding=12); bar.pack(fill="x")
        self.import_btn=ttk.Button(bar,text="＋ Importar planilhas",command=self.import_files); self.import_btn.pack(side="left",padx=4)
        self.test_btn=ttk.Button(bar,text="Testar unidade",command=self.test_selected); self.test_btn.pack(side="left",padx=4)
        ttk.Button(bar,text="Atualizar",command=self.refresh).pack(side="left",padx=4)
        ttk.Button(bar,text="Histórico",command=self.history).pack(side="left",padx=4)
        ttk.Button(bar,text="Exportar TXT",command=self.export).pack(side="left",padx=4)
        self.search=tk.StringVar(); ttk.Entry(bar,textvariable=self.search,width=24).pack(side="right")
        ttk.Label(bar,text="Buscar:").pack(side="right")
        self.search.trace_add("write",lambda *_:self.refresh())
        self.tabs=ttk.Notebook(self); self.tabs.pack(fill="both",expand=True,padx=12,pady=6)
        inv=ttk.Frame(self.tabs); self.tabs.add(inv,text="Unidades e equipamentos")
        self.units=ttk.Treeview(inv,columns=("code","name","ddns","model","nvrs","cams","last"),show="headings",height=12)
        for key,title,width in [("code","Sigla",80),("name","Unidade",220),("ddns","DDNS / acesso",240),("model","Modelo NVR",170),("nvrs","NVRs",60),("cams","Câmeras",70),("last","Último teste",145)]:
            self.units.heading(key,text=title); self.units.column(key,width=width)
        self.units.pack(fill="both",expand=True,padx=5,pady=5); self.units.bind("<<TreeviewSelect>>",self.show_devices)
        ttk.Label(inv,text="Equipamentos cadastrados",font=("Segoe UI",10,"bold")).pack(anchor="w",padx=6)
        self.devices=ttk.Treeview(inv,columns=("kind","label","address","stream","user","protocol"),show="headings",height=9)
        for key,title,width in [("kind","Tipo",75),("label","Identificação",180),("address","IP / DDNS",220),("stream","Transmissão",300),("user","Usuário",120),("protocol","Protocolo",85)]:
            self.devices.heading(key,text=title); self.devices.column(key,width=width)
        self.devices.pack(fill="both",expand=True,padx=5,pady=5)
        out=ttk.Frame(self.tabs); self.tabs.add(out,text="Resultados e histórico")
        self.output=tk.Text(out,bg="#101e30",fg="#edf4ff",font=("Consolas",10),wrap="word",padx=12,pady=12)
        self.output.pack(fill="both",expand=True)
        foot=ttk.Frame(self,padding=8); foot.pack(fill="x")
        self.status=tk.StringVar(value="Importe uma planilha para começar."); ttk.Label(foot,textvariable=self.status).pack(side="left")
        self.progress=ttk.Progressbar(foot,length=200,mode="indeterminate"); self.progress.pack(side="right")
        self.refresh(); self.after(100,self.poll)

    def selected(self):
        return self.units.selection()[0] if self.units.selection() else None

    def refresh(self):
        selected=self.selected(); self.units.delete(*self.units.get_children()); q=self.search.get().casefold()
        with core.db() as c:
            rows=c.execute("""SELECT u.*,(SELECT count(*) FROM nvrs n WHERE n.unit=u.id) nvrs,
            (SELECT count(*) FROM cameras ca JOIN nvrs n ON n.id=ca.nvr WHERE n.unit=u.id) cams,
            (SELECT max(time) FROM history h WHERE h.unit=u.id) last FROM units u ORDER BY u.name""").fetchall()
        for r in rows:
            if q and q not in " ".join(str(r[k] or "") for k in ("id","name","ddns","model")).casefold(): continue
            self.units.insert("","end",iid=r["id"],values=(r["id"],r["name"],r["ddns"],r["model"],r["nvrs"],r["cams"],r["last"] or "Não testada"))
        if selected and self.units.exists(selected): self.units.selection_set(selected); self.show_devices()
        elif self.units.get_children(): self.units.selection_set(self.units.get_children()[0]); self.show_devices()
        self.status.set(f"{len(rows)} unidade(s) cadastrada(s) • {sum(r['nvrs'] for r in rows)} NVR(s) • {sum(r['cams'] for r in rows)} câmera(s)")

    def show_devices(self,event=None):
        unit=self.selected(); self.devices.delete(*self.devices.get_children())
        if not unit:return
        with core.db() as c:
            for n in c.execute("SELECT * FROM nvrs WHERE unit=? ORDER BY label",(unit,)).fetchall():
                self.devices.insert("","end",values=("NVR",n["label"],n["public_url"] or n["private_url"],"",n["username"],n["protocol"]))
                for cam in c.execute("SELECT * FROM cameras WHERE nvr=? ORDER BY channel",(n["id"],)).fetchall():
                    self.devices.insert("","end",values=("Câmera",cam["channel"]+" - "+cam["name"],cam["ip"],cam["stream_url"],cam["username"],cam["protocol"]))

    def import_files(self):
        paths=filedialog.askopenfilenames(title="Selecione as planilhas das unidades",filetypes=[("Planilhas","*.xlsx *.csv *.md"),("Todos","*.*")])
        if not paths:return
        def work():
            totals={"units":0,"nvrs":0,"cameras":0,"errors":0}
            for path in paths:
                try:
                    r=core.import_equipment_file(path)
                    for k in ("units","nvrs","cameras"): totals[k]+=r[k]
                    self.events.put(("line",f"IMPORTADO | {Path(path).name} | {r['units']} unidade(s), {r['nvrs']} NVR(s), {r['cameras']} câmera(s)"))
                except Exception as e:
                    totals["errors"]+=1; self.events.put(("line",f"ERRO | {Path(path).name} | {e}"))
            self.events.put(("imported",totals))
        self.run(work)

    def run(self,work):
        if self.busy:return
        self.busy=True; self.import_btn.configure(state="disabled"); self.test_btn.configure(state="disabled")
        self.progress.start(10); self.output.delete("1.0","end"); self.tabs.select(1)
        def target():
            try:work()
            except Exception as e:self.events.put(("line","ERRO: "+str(e)))
            finally:self.events.put(("done",None))
        threading.Thread(target=target,daemon=True).start()

    def test_selected(self):
        unit=self.selected()
        if not unit:messagebox.showinfo("Monitor NOC","Selecione uma unidade.");return
        with core.db() as c:
            u=c.execute("SELECT * FROM units WHERE id=?",(unit,)).fetchone()
            nvrs=c.execute("SELECT * FROM nvrs WHERE unit=? ORDER BY label",(unit,)).fetchall()
        if not nvrs:messagebox.showwarning("NVR","Nenhum NVR identificado na planilha.");return
        def work():
            lines=[f"===== {u['id']} - {u['name']} ====="]
            for n in nvrs:
                lines.append("\n===== "+n["label"]+" =====")
                endpoint=n["public_url"] or n["private_url"]
                if not endpoint:lines.append("ENDEREÇO NÃO CADASTRADO");continue
                host,port=core.endpoint(endpoint); ok=core.tcp(host,port)
                lines.append(f"{host}:{port} | "+("TCP ACESSÍVEL" if ok else "SEM CONEXÃO TCP"))
                if not ok:continue
                user,password=core.get_nvr_credentials(n)
                if not user or not password:lines.append("CANAIS NÃO CONSULTADOS | Credencial não encontrada no Gerenciador de Credenciais do Windows.");continue
                try:
                    url,states,notes=discovery.status_only(endpoint,u["model"] or "",user,password,True)
                    lines.append("PROTOCOLO | "+url);lines.extend(notes)
                    for ch,state in sorted(states.items(),key=lambda x:str(x[0])):lines.append(f"CANAL {ch} | {state}")
                    if states:
                        on=sum(v=="ONLINE" for v in states.values());off=sum(v=="OFFLINE" for v in states.values())
                        lines.append(f"TOTAL {len(states)} | ONLINE {on} | OFFLINE {off} | INDETERMINADOS {len(states)-on-off}")
                    else:lines.append("STATUS INDETERMINADO | NVR acessível, mas sem estados de canais reconhecidos.")
                except Exception as e:lines.append("FALHA NA CONSULTA | "+type(e).__name__+": "+str(e))
            result="\n".join(lines)
            with core.db() as c:c.execute("INSERT INTO history VALUES (?,?,?)",(datetime.now().isoformat(timespec="seconds"),unit,result))
            self.events.put(("line",result))
        self.run(work)

    def history(self):
        unit=self.selected()
        if not unit:messagebox.showinfo("Histórico","Selecione uma unidade.");return
        with core.db() as c:rows=c.execute("SELECT time,result FROM history WHERE unit=? ORDER BY time DESC LIMIT 30",(unit,)).fetchall()
        self.output.delete("1.0","end")
        for r in rows:self.output.insert("end",r["time"]+"\n"+r["result"]+"\n\n")
        self.tabs.select(1)

    def export(self):
        data=self.output.get("1.0","end-1c")
        if not data.strip():messagebox.showinfo("Exportar","Não há resultados para exportar.");return
        p=filedialog.asksaveasfilename(defaultextension=".txt",filetypes=[("Texto","*.txt")])
        if p:Path(p).write_text(data,encoding="utf-8");self.status.set("Relatório exportado.")

    def poll(self):
        while True:
            try:kind,value=self.events.get_nowait()
            except queue.Empty:break
            if kind=="line":self.output.insert("end",value+"\n");self.output.see("end")
            elif kind=="imported":
                self.refresh();self.status.set(f"Importação: {value['units']} unidade(s), {value['nvrs']} NVR(s), {value['cameras']} câmera(s), {value['errors']} erro(s)")
                messagebox.showinfo("Importação concluída",self.status.get())
            elif kind=="done":
                self.busy=False;self.progress.stop();self.import_btn.configure(state="normal");self.test_btn.configure(state="normal")
                self.refresh()
        self.after(100,self.poll)

if __name__=="__main__":MonitorNOC().mainloop()
