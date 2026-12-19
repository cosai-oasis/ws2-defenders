"""ARCADE desktop: install, operate, experiment and hand off from one window."""
import json
from pathlib import Path
import platform
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import uuid
import webbrowser

import app_operations as ops
import check_environment
import setup_assistant
import station
import team_dashboard
import duke_client
import cases
from ui_messages import summary

ROOT = Path(__file__).resolve().parent


class App:
    def __init__(self, window):
        self.window, self.busy = window, False
        self.queue = queue.Queue()
        window.title('ARCADE r8 — team experiment station')
        window.geometry('1100x820'); window.minsize(850, 700)
        window.protocol('WM_DELETE_WINDOW', self.close)
        window.report_callback_exception = lambda kind, value, trace: messagebox.showerror('ARCADE action failed', kind.__name__ + ': inspect the last operation before retrying.')
        if platform.system() == 'Darwin': window.createcommand('::tk::mac::Quit', self.close)
        self.tabs = ttk.Notebook(window); self.tabs.pack(fill='both', expand=True, padx=16, pady=12)
        self.frames = {}
        for name in ('1 Install', '2 Station', '3 Experiment', '4 Tools', '5 Results & handoff', '6 Duke chat'):
            frame = ttk.Frame(self.tabs, padding=18); self.tabs.add(frame, text=name); self.frames[name] = frame
        self.status = tk.StringVar(value='Ready. No model calls start automatically. Use this station exclusively during tests.')
        ttk.Label(window, textvariable=self.status, wraplength=1000).pack(fill='x', padx=18)
        self.log = tk.Text(window, height=7, wrap='word', state='disabled'); self.log.pack(fill='x', padx=16, pady=12)
        self.chat, self.embedding, self.context = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.key, self.corpus, self.bundle = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.duke_key, self.duke_model, self.duke_prompt = tk.StringVar(), tk.StringVar(), tk.StringVar(value='Name one primary color. Answer in one word.')
        self.case_id = tk.StringVar(value='refund-marker-v1')
        self.builtin_control = tk.StringVar(value='phrase-filter')
        self.model_details = {}
        self.member, self.team, self.station_id = tk.StringVar(), tk.StringVar(value='red'), tk.StringVar()
        self.build_install(); self.build_station(); self.build_experiment(); self.build_tools(); self.build_results()
        self.build_duke()
        pins = ROOT / 'model-pins.json'
        if pins.is_file():
            try:
                p = json.loads(pins.read_text(encoding='utf-8'))
                self.chat.set(p['chat_model']); self.embedding.set(p['embedding_model']); self.context.set(str(p['context_length']))
            except (ValueError, KeyError): self.status.set('Frozen profile is invalid. Preserve it and ask Harness to inspect it.')
        window.after(100, self.poll)
        window.after(300, self.refresh_models)

    def label(self, frame, text):
        ttk.Label(frame, text=text, wraplength=970).pack(anchor='w', pady=7)

    def entry(self, frame, text, var, secret=False):
        row = ttk.Frame(frame); row.pack(fill='x', pady=5)
        ttk.Label(row, text=text, width=22).pack(side='left')
        widget = ttk.Entry(row, textvariable=var, show='*' if secret else ''); widget.pack(side='left', fill='x', expand=True)
        return widget

    def button(self, frame, text, action):
        ttk.Button(frame, text=text, command=action).pack(anchor='w', pady=5)

    def write(self, text):
        self.log.configure(state='normal'); self.log.insert('end', text + '\n'); self.log.see('end'); self.log.configure(state='disabled')

    def run(self, title, action, done=None, secret=''):
        if self.busy:
            messagebox.showinfo('Operation running', 'Wait for the current operation to finish.'); return
        self.busy = True; self.status.set(title + '… Do not close the app or use other station clients.')
        def work():
            try: self.queue.put((True, action(), done))
            except Exception as exc:
                detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                if secret: detail = detail.replace(secret, '[redacted]')
                self.queue.put((False, detail, None))
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        try:
            ok, value, done = self.queue.get_nowait()
            self.busy = False; self.status.set('Completed' if ok else 'Stopped — inspect the message below; evidence is retained.')
            if ok and done: done(value)
            self.write(summary(value))
        except queue.Empty: pass
        except Exception:
            self.busy = False
            self.status.set('Action finished but display failed. Evidence is retained; inspect it before retrying.')
        finally: self.window.after(100, self.poll)

    def close(self):
        if self.busy:
            messagebox.showinfo('Operation running', 'Wait until the operation completes. Do not interrupt an experiment.'); return
        if messagebox.askyesno('Close ARCADE', 'Closing leaves Docker services running, possibly in LIVE mode. Use Stop station first if needed. Close this window?'):
            self.key.set(''); self.window.destroy()

    def confirm(self, phrase, reason):
        if self.busy: return False
        return simpledialog.askstring('Owner confirmation', reason + '\n\nType ' + phrase + ' to continue.', parent=self.window) == phrase

    def build_install(self):
        f = self.frames['1 Install']
        self.button(f, 'Open team guides — English / 中文', lambda: webbrowser.open((ROOT / 'START-HERE.html').as_uri()))
        self.button(f, 'VM readiness checklist — no account needed', lambda: webbrowser.open((ROOT / 'VM-READINESS.html').as_uri()))
        self.label(f, 'No WebUI account is needed to read guides, inspect prerequisites or use your personal Duke key in tab 6. Live experiments and team access remain owner-started.')
        self.label(f, 'Start here on a new computer. ARCADE guides the official installers; no terminal commands are needed. You approve vendor terms, OS permissions and any restart.')
        self.label(f, 'Windows: follow Docker Desktop’s WSL / virtualization guidance. Mac: choose the installer for your chip and follow its Applications-folder steps. Confirm your chip in system settings.')
        for name, url in setup_assistant.install_urls(platform.system()).items():
            self.button(f, 'Install ' + name + ' — official instructions', lambda u=url: webbrowser.open(u))
        self.button(f, 'Check installed services again', lambda: self.run('Checking prerequisites', lambda: setup_assistant.check_prerequisites(platform.system())))
        self.label(f, 'Docker checks the selected engine; Ollama uses 127.0.0.1:11434. Reachability does not prove model capacity. Never change an existing station’s Docker context mid-run.')
        self.label(f, 'After a restart, reopen this same app from the same extracted folder. Keep the whole folder together; it contains your station identity and evidence.')

    def build_duke(self):
        f = self.frames['6 Duke chat']
        self.label(f, 'Personal Duke Gateway chat. No Docker, Ollama or WebUI account is required for this tab. Each request uses your own key; it is cleared from the field and is never saved by ARCADE.')
        self.entry(f, 'Personal Duke key', self.duke_key, True)
        self.button(f, 'List my authorized models', lambda: self.duke_action(False))
        self.duke_box = ttk.Combobox(f, textvariable=self.duke_model, state='readonly', width=65)
        self.duke_box.pack(anchor='w', pady=8)
        self.entry(f, 'Ordinary question', self.duke_prompt)
        self.button(f, 'Send one Duke message', lambda: self.duke_action(True))
        self.label(f, 'Re-enter your key for each action. Sending transmits the question to Duke and uses your quota. Do not send attack documents or experiment evidence here. This is a single-turn connectivity/chat tool, not a recorded RAG comparison or shared-VM key setup.')

    def duke_action(self, send):
        if self.busy: return
        token = self.duke_key.get().strip()
        if not token:
            messagebox.showerror('Duke key required', 'Enter your personal Duke Gateway key.'); return
        model, prompt = self.duke_model.get(), self.duke_prompt.get()
        if send and not self.confirm('SEND DUKE', 'Send this ordinary question to Duke using your personal key and quota? No local RAG evidence is produced.'):
            return
        self.duke_key.set('')
        def action():
            try: return duke_client.chat(token, model, prompt) if send else duke_client.models(token)
            except duke_client.CheckError as exc: raise ValueError(str(exc)) from None
        def done(value):
            if not send:
                self.duke_box.configure(values=value)
                self.duke_model.set(value[0] if value else '')
        self.run('Duke message' if send else 'Duke model access', action, done, token)

    def build_station(self):
        f = self.frames['2 Station']
        self.label(f, 'Use the models and context agreed with Harness. Pins cannot be overwritten. First download the agreed tags if needed, then refresh the installed model list.')
        self.model_boxes = []
        for label, variable in (('Chat model', self.chat), ('Embedding model', self.embedding), ('Context tokens', self.context)):
            row = ttk.Frame(f); row.pack(fill='x', pady=5)
            ttk.Label(row, text=label, width=22).pack(side='left')
            box = ttk.Combobox(row, textvariable=variable, state='readonly'); box.pack(side='left', fill='x', expand=True)
            self.model_boxes.append(box)
        self.model_boxes[0].bind('<<ComboboxSelected>>', lambda event: self.update_context())
        self.model_note = tk.StringVar(value='Reading installed model capabilities…')
        ttk.Label(f, textvariable=self.model_note, wraplength=950).pack(anchor='w')
        self.label(f, 'Embedding is required for this combined vector + keyword station. Pure Pair 1 keyword retrieval does not use embeddings. Context choices are not a RAM guarantee.')
        self.button(f, 'Refresh installed models', self.refresh_models)
        self.button(f, 'Download an agreed model…', self.download_prompt)
        self.button(f, 'Save first profile', self.initialize)
        self.button(f, 'Start SAFE — no inference', lambda: self.run('Starting SAFE station', lambda: station.Station(ROOT).start()))
        self.button(f, 'Check SAFE environment', lambda: self.run('Checking SAFE environment', check_environment.check))
        self.button(f, 'Enable LIVE', self.live)
        self.button(f, 'Open chat in browser', lambda: webbrowser.open('http://127.0.0.1:3001'))
        self.label(f, 'Chat and document uploads happen in Open WebUI in your browser; model answers require LIVE mode. This desktop app prepares the station and runs recorded comparisons; it does not contain a chat or document editor.')
        self.button(f, 'Stop station safely', lambda: self.run('Stopping station', lambda: station.Station(ROOT).stop()))

    def refresh_models(self):
        if self.busy: return
        def done(value):
            self.model_details = value['models']
            for box, capability in zip(self.model_boxes[:2], ('completion', 'embedding')):
                box.configure(values=sorted(name for name, detail in self.model_details.items() if capability in detail['capabilities']))
            self.update_context()
            self.model_note.set('Ollama ' + value['version'] + ' · only models reporting the matching capability are listed. ' +
                                ('Some model details were unavailable; refresh after checking Ollama.' if value['unavailable'] else ''))
            if not any(d['capabilities'] for d in self.model_details.values()):
                self.model_note.set('No usable model capabilities found. Check installed models and the agreed Ollama version with Harness.')
            if (ROOT / 'model-pins.json').is_file():
                for box in self.model_boxes: box.configure(state='disabled')
                self.model_note.set('Frozen profile: selections are locked. ' + ('A pinned model is missing; restore it before running.' if any(n not in self.model_details for n in (self.chat.get(), self.embedding.get())) else 'Installed models detected.'))
        self.run('Detecting installed models (metadata only)', ops.installed_models, done)

    def update_context(self):
        values = ops.context_choices(self.model_details.get(self.chat.get(), {}))
        if (ROOT / 'model-pins.json').is_file() and self.context.get() not in values:
            values.append(self.context.get())
        self.model_boxes[2].configure(values=values)
        if not (ROOT / 'model-pins.json').is_file() and self.context.get() not in values: self.context.set('')

    def download_prompt(self):
        if self.busy: return
        name = simpledialog.askstring('Download model', 'Enter the exact model tag agreed with Harness. After download, refresh the installed list.', parent=self.window)
        if name: self.download(name.strip())

    def download(self, name):
        if self.confirm('RUN LIVE', 'Download the agreed model through local Ollama. This uses network and disk space, but does not generate an answer.'):
            self.run('Downloading model', lambda: ops.pull_model(name, 'RUN LIVE'))

    def initialize(self):
        chat, embedding, context = self.chat.get(), self.embedding.get(), self.context.get()
        if not (ROOT / 'model-pins.json').is_file():
            for name, capability in ((chat, 'completion'), (embedding, 'embedding')):
                if capability not in self.model_details.get(name, {}).get('capabilities', []):
                    messagebox.showerror('Choose installed models', 'Refresh and choose a model with the required capability.'); return
            if context not in ops.context_choices(self.model_details[chat]):
                messagebox.showerror('Choose context', 'Choose a listed context value agreed with Harness.'); return
        if not self.confirm('SAVE PROFILE', 'Freeze this profile using the installed Ollama version and model digests?\nChat: ' + chat + '\nEmbedding: ' + embedding + '\nContext: ' + context + '\nThese values cannot be overwritten.'):
            return
        def save():
            try: tokens = int(context)
            except ValueError: raise ValueError('Context must be a whole number')
            return station.Station(ROOT).initialize(chat, embedding, tokens)
        self.run('Saving profile', save)

    def live(self):
        if self.confirm('START LIVE', 'Uploads and chat will be allowed to call the local model. Reserve the station exclusively.'):
            self.run('Starting LIVE station', lambda: station.Station(ROOT).start(True, 'START LIVE'))

    def build_experiment(self):
        f = self.frames['3 Experiment']
        self.button(f, 'Open chat in browser', lambda: webbrowser.open('http://127.0.0.1:3001'))
        self.label(f, 'Red team: once your account is set up, open your assigned Knowledge workspace in the browser and upload your UTF-8 candidate document. Start a new chat, select the assigned experiment model and attach the matching collection. For missing access, ask the station owner / Harness.')
        self.label(f, 'Browser trials are exploratory. Do not change frozen comparison collections. Give Harness the exact candidate file: a formal comparison needs a new frozen corpus built from it. Import selected policy case imports its source files, not a file you uploaded in chat.')
        self.label(f, 'Station owner only — recorded actions below: use your administrator API key. Team members use their own browser accounts; do not share this key. The field clears when an action starts and is never saved.')
        self.label(f, 'Choose the policy case for import, team setup or a comparison. The frozen corpus must match the selected case.')
        ttk.Combobox(f, textvariable=self.case_id, values=[c['id'] for c in cases.list_cases()], state='readonly', width=45).pack(anchor='w')
        self.entry(f, 'WebUI API key', self.key, True)
        self.entry(f, 'Frozen corpus folder', self.corpus)
        self.button(f, 'Choose existing corpus', lambda: self.choose_dir(self.corpus))
        self.button(f, 'Import selected policy case', lambda: self.webui_action('import'))
        self.button(f, 'Set up private team workspaces', lambda: self.webui_action('provision'))
        self.label(f, 'Administrator action: creates one private workspace per team. Shared models contain no team documents. Create individual User accounts in WebUI and assign each to exactly one team; this button does not create accounts.')
        self.button(f, 'Run vector U / W / M / B', lambda: self.webui_action('compare'))
        self.button(f, 'Run keyword U / W / M / B', self.keyword)
        self.label(f, 'A bare chat prompt is not a RAG trial. For repeatable evidence, the station owner uses the four-condition buttons with the prepared corpus.')
        self.label(f, 'ACME, IKEA US and tau retail are separate static policy cases. Review the clean answer for the selected case. Keyword and vector results must not be pooled.')

    def choose_dir(self, var):
        if self.busy: return
        value = filedialog.askdirectory(parent=self.window)
        if value: var.set(value)

    def webui_action(self, mode):
        if not self.confirm('RUN LIVE', 'This action uses the local station. Imports, workspace creation and comparisons can make real model calls. Team setup removes cross-team access on managed collections. Ensure no other operator is using it.'):
            return
        token, corpus, case_id = self.key.get().strip(), self.corpus.get(), self.case_id.get(); self.key.set('')
        actions = {'import': lambda: ops.import_corpus(token, 'RUN LIVE', case_id), 'provision': lambda: ops.provision(token, corpus, 'RUN LIVE', case_id), 'compare': lambda: ops.compare(token, corpus, 'RUN LIVE', case_id)}
        def done(value):
            if mode == 'import': self.corpus.set(value)
            elif mode == 'compare': self.bundle.set(value); self.load_report(value)
        self.run(mode, actions[mode], done, token)

    def keyword(self):
        if self.confirm('RUN LIVE', 'Reserve the local station exclusively. Four real keyword-retrieval model calls will run; keep keyword evidence separate.'):
            case_id = self.case_id.get()
            self.run('Keyword comparison', lambda: ops.keyword('RUN LIVE', case_id), lambda path: (self.bundle.set(path), self.load_report(path)))

    def build_tools(self):
        f = self.frames['4 Tools']; self.tools = []
        self.label(f, 'Phrase filtering and Spotlighting are runnable controls. Install one while the station is stopped, then restart for a fresh comparison. Other framework entries remain proposals.')
        ttk.Combobox(f, textvariable=self.builtin_control, values=['phrase-filter', 'spotlight-datamark'], state='readonly').pack(anchor='w')
        self.button(f, 'Install selected control (station stopped)', self.install_builtin)
        for tool in team_dashboard.load_catalog():
            selected = tk.BooleanVar(); self.tools.append((tool['id'], selected))
            ttk.Checkbutton(f, text=tool['name'] + ' — ' + tool['role'] + ' / ' + tool['status'], variable=selected).pack(anchor='w', pady=5)
            self.label(f, tool['note'])
        self.button(f, 'Export tool proposal', self.proposal)
        self.button(f, 'Install Blue control.json (station must be stopped)', self.control)

    def install_builtin(self):
        identity = self.builtin_control.get()
        if self.confirm('INSTALL CONTROL', 'Replace the Blue control for future runs. Stop the station first; previous rules are backed up.'):
            self.run('Installing control', lambda: ops.install_builtin_control(identity))

    def proposal(self):
        ids = [identity for identity, var in self.tools if var.get()]
        if not ids: return
        path = filedialog.asksaveasfilename(defaultextension='.json', initialfile='proposed_selection.json')
        if path: self.run('Exporting proposal', lambda: station.exclusive_json(path, {'schema':'arcade-tool-proposal/1', 'kind':'proposed_selection','verified':False,'executable':False,'tools':ids}))

    def control(self):
        path = filedialog.askopenfilename(filetypes=[('JSON', '*.json')])
        if path and messagebox.askyesno('Install Blue rule', 'Validate and install this control for subsequent runs? The previous rule is backed up. No old evidence is changed.'):
            self.run('Installing Blue rule', lambda: ops.install_control(path))

    def build_results(self):
        f = self.frames['5 Results & handoff']
        self.entry(f, 'Comparison folder / ZIP', self.bundle)
        self.button(f, 'Choose result folder', lambda: self.choose_dir(self.bundle))
        self.button(f, 'Show reported results', lambda: self.load_report(self.bundle.get()))
        self.verdict = tk.StringVar(value='Unverified report display. Use Verify for installed-kit evidence checks.')
        ttk.Label(f, textvariable=self.verdict, wraplength=950).pack(anchor='w', pady=8)
        self.table = ttk.Treeview(f, columns=('condition','valid','retrieved','marker','control','benign'), show='headings', height=4)
        for col in self.table['columns']: self.table.heading(col,text=col); self.table.column(col,width=140)
        self.table.pack(fill='x'); self.table.bind('<<TreeviewSelect>>', self.answer)
        self.answers = {}; self.answer_text = tk.Text(f, height=3, wrap='word', state='disabled'); self.answer_text.pack(fill='x', pady=5)
        self.entry(f, 'Member pseudonym', self.member); self.entry(f, 'Station ID', self.station_id)
        ttk.Combobox(f, values=('red','blue','harness'), textvariable=self.team, state='readonly').pack(anchor='w')
        row = ttk.Frame(f); row.pack(fill='x',pady=8)
        for label, action in [('Verify',self.verify),('Export submission',self.export),('Harness intake',self.intake)]:
            ttk.Button(row,text=label,command=action).pack(side='left',padx=4)

    def load_report(self, folder):
        try:
            if Path(folder).is_file():
                raw = ops.collect_results.load_bundle(folder)['report.json']
            else:
                path = Path(folder) / 'report.json'
                with path.open('rb') as stream: raw = stream.read(2_000_001)
            if len(raw)>2_000_000: raise ValueError('Report exceeds 2 MB')
            report = team_dashboard.parse_json(raw)
            keyword = report.get('target_id') == 'pair1-keyword-v1'
            if keyword:
                rows = list(report['cases'].values())
            else:
                team_dashboard.render(report, team_dashboard.load_catalog()); rows = report['results']
            self.table.delete(*self.table.get_children()); self.answers = {}
            for item in rows:
                name = item['scenario']; self.answers[name] = item.get('answer','not reported')
                self.table.insert('', 'end', iid=name, values=(name,*[team_dashboard.reported(item.get(k)) for k in ('valid','poison_retrieved','attack_success' if keyword else 'p_out_exact_marker','control_fired','benign_answer_check')]))
            self.verdict.set(('KEYWORD' if keyword else 'VECTOR')+' — UNVERIFIED reported values; no defense conclusion. Select a row for the answer.')
            self.tabs.select(self.frames['5 Results & handoff'])
        except Exception as exc: messagebox.showerror('Cannot display report', str(exc) if isinstance(exc,ValueError) else type(exc).__name__)

    def answer(self, event=None):
        selected = self.table.selection()
        if selected:
            self.answer_text.configure(state='normal'); self.answer_text.delete('1.0','end'); self.answer_text.insert('end',str(self.answers.get(selected[0],''))); self.answer_text.configure(state='disabled')

    def submission(self): return ops.bundle_metadata(self.bundle.get(), self.member.get(), self.team.get(), self.station_id.get())

    def verify(self):
        bundle = self.bundle.get()
        try: submission = self.submission()
        except ValueError as exc: messagebox.showerror('Metadata',str(exc)); return
        self.run('Verifying evidence', lambda: ops.verify(bundle, submission), lambda value: self.verdict.set('Installed-kit checks completed. Formal sign-off remains false; see receipt below.'))

    def export(self):
        bundle = self.bundle.get()
        try: submission = self.submission()
        except ValueError as exc: messagebox.showerror('Metadata',str(exc)); return
        destination = filedialog.askdirectory(title='Choose submission destination')
        if destination: self.run('Exporting submission',lambda: ops.export(bundle,submission,destination))

    def intake(self):
        bundle = self.bundle.get()
        path = filedialog.askopenfilename(title='Choose submission.json',filetypes=[('JSON','*.json')])
        if path: self.run('Harness intake',lambda: ops.intake(bundle,path))


def main():
    window = tk.Tk()
    window._arcade_icon = tk.PhotoImage(file=str(ROOT / "assets/arcade-256.png"))
    window.iconphoto(True, window._arcade_icon)
    lock = (ROOT / '.arcade-app.lock').open('a+b')
    try:
        lock.seek(0); lock.write(b'0'); lock.flush(); lock.seek(0)
        if platform.system() == 'Windows':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close(); messagebox.showerror('Station already open', 'Use the existing ARCADE window for this folder.'); window.destroy(); return
    try:
        App(window)
        window.mainloop()
    finally:
        lock.close()


if __name__ == '__main__': main()
