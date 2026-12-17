"""Local, session-only credential entry. Keys are never written to project files."""

import os
import re
import socket
import threading
import webbrowser
from pathlib import Path

from dotenv import load_dotenv


def configure():
    import tkinter as tk
    from tkinter import messagebox, ttk

    load_dotenv(Path(__file__).with_name(".env"), override=False)
    win = tk.Tk()
    win.title("SWARM | Private AI setup")
    win.resizable(False, False)
    ui = ttk.Frame(win, padding=24)
    ui.pack()
    ttk.Label(
        ui, text="AI providers for this session", font=("Segoe UI", 16, "bold")
    ).pack(anchor="w")
    ttk.Label(
        ui,
        text="Use newly issued keys. Blank key fields skip Gemini and NVIDIA.\nKeys entered here stay in memory until this server stops.",
        justify="left",
    ).pack(anchor="w", pady=10)

    def field(label, value="", secret=False):
        row = ttk.Frame(ui)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=label, width=21).pack(side="left")
        x = ttk.Entry(row, width=40, show="*" if secret else "")
        x.insert(0, value)
        x.pack(side="left")
        return x

    g = field("Gemini key", secret=True)
    gm = field("Gemini model", "gemini-3.1-flash-lite")
    router = field("OpenRouter key", secret=True)
    free = tk.BooleanVar(value=True)
    ttk.Checkbutton(
        ui,
        text="Use OpenRouter Free (blank uses the existing environment key)",
        variable=free,
    ).pack(anchor="w", pady=6)
    nv = field("NVIDIA key", secret=True)
    nv2 = field("NVIDIA backup", secret=True)
    nm = field("NVIDIA model", "meta/llama-3.3-70b-instruct")
    consent = tk.BooleanVar()
    ttk.Checkbutton(
        ui,
        text="I verified free access for any Gemini or NVIDIA keys I entered.",
        variable=consent,
    ).pack(anchor="w", pady=10)
    ttk.Label(
        ui,
        text="Requests and prior constraints can go to enabled providers.\nGemini and NVIDIA billing depends on your account.\nPriority runs from Gemini to OpenRouter Free to NVIDIA to local rules.",
    ).pack(anchor="w")
    chosen = {}

    def launch():
        if nv2.get().strip() and not nv.get().strip():
            messagebox.showwarning(
                "Check credentials", "Enter the primary NVIDIA key first."
            )
            return
        if (g.get().strip() or nv.get().strip()) and not consent.get():
            messagebox.showwarning(
                "Check access", "Confirm free access or leave those keys blank."
            )
            return
        settings = {
            "SWARM_MODE": "auto",
            "SWARM_ALLOW_MODEL": "no",
            "SWARM_ALLOW_NVIDIA": "no",
            "SWARM_ALLOW_OPENROUTER": "yes" if free.get() else "no",
            "PORT": "8766",
        }
        for key, model, env, flag, mid in [
            (g, gm, "GOOGLE_API_KEY", "SWARM_ALLOW_MODEL", "GEMINI_MODEL"),
            (nv, nm, "NVIDIA_API_KEY", "SWARM_ALLOW_NVIDIA", "NVIDIA_MODEL"),
        ]:
            if key.get().strip():
                if not re.fullmatch(r"[A-Za-z0-9_.:/-]+", model.get().strip()):
                    messagebox.showwarning("Model missing", "Enter a valid model ID.")
                    return
                settings.update(
                    {env: key.get().strip(), flag: "yes", mid: model.get().strip()}
                )
        settings["NVIDIA_API_KEY_2"] = nv2.get().strip()
        if free.get() and router.get().strip():
            settings["OPENROUTER_API_KEY"] = router.get().strip()
        with socket.socket() as check:
            if check.connect_ex(("127.0.0.1", 8766)) == 0:
                messagebox.showwarning(
                    "Already running", "Stop the previous AI server with Ctrl+C first."
                )
                return
        chosen.update(settings)
        win.destroy()

    ttk.Button(ui, text="Start private session", command=launch).pack(
        fill="x", pady=(15, 0)
    )
    win.mainloop()
    return chosen


if __name__ == "__main__":
    settings = configure()
    if settings:
        import uvicorn

        os.environ.update(settings)
        threading.Timer(3, webbrowser.open, args=["http://127.0.0.1:8766"]).start()
        uvicorn.run("backend.main:app", host="127.0.0.1", port=8766)
