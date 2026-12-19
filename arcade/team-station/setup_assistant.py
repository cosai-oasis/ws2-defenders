"""Development prerequisite wizard. Does not configure or run experiments."""
import http.client
import json
import os
from pathlib import Path
import platform
import queue
import shutil
import subprocess
import threading
import webbrowser


def install_urls(system):
    if system not in ("Windows", "Darwin"):
        raise ValueError("This wizard currently supports Windows and macOS only.")
    slug = "windows" if system == "Windows" else "mac"
    return {"Docker": f"https://docs.docker.com/desktop/setup/install/{slug}-install/",
            "Ollama": "https://ollama.com/download"}


def docker_path(system):
    candidates = [Path("/Applications/Docker.app/Contents/Resources/bin/docker")]
    if system == "Windows":
        candidates = [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/DockerDesktop/resources/bin/docker.exe",
                      Path(os.environ.get("ProgramFiles", "")) / "Docker/Docker/resources/bin/docker.exe"]
    known = next((str(p) for p in candidates if p.is_absolute() and p.is_file()), None)
    if known:
        return known
    found = shutil.which("docker")
    if found and Path(found).is_absolute() and not Path(found).resolve().is_relative_to(Path.cwd().resolve()):
        return found
    return None


def docker_check(executable):
    options = dict(stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8, shell=False)
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        info = subprocess.run([executable, "info", "--format", "{{.OSType}}"], **options)
        compose = subprocess.run([executable, "compose", "version", "--short"], **options)
        return info.returncode == compose.returncode == 0 and info.stdout.strip() == "linux" and bool(compose.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def ollama_check():
    connection = http.client.HTTPConnection("127.0.0.1", 11434, timeout=3)
    try:
        connection.request("GET", "/api/version")
        response = connection.getresponse()
        body = response.read(4097)
        if response.status != 200 or len(body) > 4096:
            return False
        value = json.loads(body)
        return isinstance(value, dict) and isinstance(value.get("version"), str) and bool(value["version"].strip())
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def check_prerequisites(system):
    install_urls(system)
    docker = docker_path(system)
    return {"Docker": bool(docker and docker_check(docker)), "Ollama": ollama_check()}


def main():
    import tkinter as tk
    from tkinter import ttk, messagebox
    system = platform.system()
    window = tk.Tk()
    window.title("ARCADE — installation guide (development preview)")
    window.geometry("760x650")
    window.minsize(700, 620)
    try:
        urls = install_urls(system)
    except ValueError as error:
        messagebox.showerror("Unsupported platform", str(error)); window.destroy(); return
    frame = ttk.Frame(window, padding=24); frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="1. Install prerequisites", font=("Arial", 19, "bold")).pack(anchor="w")
    ttk.Label(frame, text=f"Operating system: {system}. Confirm your processor in system settings.").pack(anchor="w", pady=8)
    instruction = ("Choose the installer matching your processor. Install and open Docker Desktop. "
                   "On Windows, follow its WSL / restart guidance. On Mac, follow its Applications-folder instructions. "
                   "Then install and open Ollama. Return here and check again. No commands to copy.")
    ttk.Label(frame, text=instruction, wraplength=700).pack(anchor="w", pady=8)
    for name, url in urls.items():
        ttk.Button(frame, text=f"Open official {name} installation page", command=lambda u=url: webbrowser.open(u)).pack(anchor="w", pady=4)
    ttk.Label(frame, text="You approve vendor terms (including Docker licensing), system permissions and any restart. ARCADE will not silently install or upgrade software.", wraplength=700).pack(anchor="w", pady=12)
    status = tk.StringVar(value="Click Check again after installation. Existing installations are reused.")
    ttk.Label(frame, textvariable=status, wraplength=700).pack(anchor="w", pady=8)
    results = queue.Queue()
    def work():
        try: results.put(check_prerequisites(system))
        except Exception: results.put(None)
    def poll():
        try: result = results.get_nowait()
        except queue.Empty: window.after(100, poll); return
        button.configure(state="normal")
        if result is None:
            status.set("Check failed. Reopen Docker Desktop and Ollama, then try again.")
        else:
            status.set("\n".join(f"{name}: {'service reachable' if ok else 'not ready — install/open the app, then retry'}" for name, ok in result.items()))
    def check():
        button.configure(state="disabled"); status.set("Checking the selected Docker engine and Ollama at 127.0.0.1:11434…")
        threading.Thread(target=work, daemon=True).start(); window.after(100, poll)
    button = ttk.Button(frame, text="Check again", command=check); button.pack(anchor="w", pady=8)
    ttk.Label(frame, text="Preview only: these checks do not prove model capacity or experiment readiness. Station setup, model pins, testing and export are not connected to this window yet.", wraplength=700).pack(anchor="w", pady=12)
    window.mainloop()


if __name__ == "__main__":
    main()
