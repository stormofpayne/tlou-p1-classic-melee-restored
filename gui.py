"""Classic Melee Restored - windowed installer (PyInstaller entry point).

Asks where The Last of Us Part I is installed (the folder that contains tlou-i.exe), then installs or
uninstalls the mod. The work itself is done by classic_melee_restored.py.

The built exe also accepts a command line, for automation and testing:
    ClassicMeleeRestored.exe install | uninstall | status "<game folder>"
    ClassicMeleeRestored.exe --version
Without a console the output goes to ClassicMeleeRestored.log next to the exe.
"""
import os
import queue
import sys
import threading
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import classic_melee_restored as cmr

TITLE = "%s %s - The Last of Us Part I" % (cmr.MOD, cmr.VERSION)


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(TITLE)
        self.root.minsize(680, 400)
        self.game = None
        self.busy = False
        self.events = queue.Queue()

        frame = ttk.Frame(self.root, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Game folder (the one that contains tlou-i.exe):").pack(anchor="w")
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(4, 10))
        self.folder = tk.StringVar()
        ttk.Entry(row, textvariable=self.folder, state="readonly").pack(side="left", fill="x", expand=True)
        self.browse_button = ttk.Button(row, text="Browse...", command=self.browse)
        self.browse_button.pack(side="left", padx=(6, 0))

        box = ttk.Frame(frame)
        box.pack(fill="both", expand=True)
        self.text = tk.Text(box, height=16, wrap="word", state="disabled", font=("Consolas", 9))
        bar = ttk.Scrollbar(box, command=self.text.yview)
        self.text.configure(yscrollcommand=bar.set)
        self.text.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Close", command=self.close).pack(side="right")
        self.uninstall_button = ttk.Button(buttons, text="Uninstall", state="disabled",
                                           command=lambda: self.start("uninstall"))
        self.uninstall_button.pack(side="right", padx=(0, 6))
        self.install_button = ttk.Button(buttons, text="Install", state="disabled",
                                         command=lambda: self.start("install"))
        self.install_button.pack(side="right", padx=(0, 6))

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.log("Choose the folder where The Last of Us Part I is installed.")
        self.root.after(150, self.browse)          # the only question: where the game is
        self.root.after(100, self.poll)

    # ---- helpers ---------------------------------------------------------------------------------------
    def log(self, line):
        self.text.configure(state="normal")
        self.text.insert("end", line + "\n")
        self.text.see("end")
        self.text.configure(state="disabled")

    def set_buttons(self, enabled):
        state = "normal" if enabled else "disabled"
        for button in (self.install_button, self.uninstall_button, self.browse_button):
            button.configure(state=state)

    # ---- actions ---------------------------------------------------------------------------------------
    def browse(self):
        if self.busy:
            return
        folder = filedialog.askdirectory(parent=self.root, mustexist=True,
                                         title="Where is The Last of Us Part I installed?")
        if not folder:
            return
        folder = os.path.normpath(folder)
        try:
            game = cmr.find_game(folder)
        except cmr.GameNotFound:
            messagebox.showerror(TITLE, "Could not find the game.\n\ntlou-i.exe is not in:\n%s" % folder,
                                 parent=self.root)
            return
        self.game = game
        self.folder.set(game.dir)
        self.show_status()

    def show_status(self):
        self.log("")
        self.log("Game folder: %s" % self.game.dir)
        try:
            installed, lines = cmr.status(self.game)
        except (cmr.ModError, cmr.GameNotFound) as e:
            self.log("ERROR: %s" % e)
            self.set_buttons(False)
            self.browse_button.configure(state="normal")
            return
        for line in lines:
            self.log("  " + line)
        self.install_button.configure(text="Reinstall" if installed else "Install")
        self.set_buttons(True)

    def start(self, action):
        if self.busy or not self.game:
            return
        self.busy = True
        self.set_buttons(False)
        self.log("")
        self.log("%s..." % action.capitalize())
        threading.Thread(target=self.work, args=(action, self.game), daemon=True).start()

    def work(self, action, game):
        def log(line):
            self.events.put(("log", line))
        try:
            (cmr.install if action == "install" else cmr.uninstall)(game, log)
            self.events.put(("done", action, None))
        except (cmr.ModError, cmr.GameNotFound) as e:
            self.events.put(("done", action, str(e)))
        except Exception:                                    # unexpected: show everything
            self.events.put(("log", traceback.format_exc()))
            self.events.put(("done", action, "unexpected error (details above)"))

    def poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "log":
                    self.log(event[1])
                    continue
                _, action, error = event
                self.busy = False
                if error:
                    self.log("ERROR: %s" % error)
                    messagebox.showerror(TITLE, "%s failed:\n\n%s" % (action.capitalize(), error), parent=self.root)
                elif action == "install":
                    messagebox.showinfo(TITLE, "Classic Melee Restored is installed.\n\nYou can start the game.",
                                        parent=self.root)
                else:
                    messagebox.showinfo(TITLE, "Classic Melee Restored was uninstalled.\n\n"
                                        "The game files are back to the original ones.", parent=self.root)
                self.show_status()
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def close(self):
        if self.busy:
            messagebox.showwarning(TITLE, "Please wait until the current operation finishes.", parent=self.root)
            return
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    if len(sys.argv) > 1:                                    # command line mode
        out = sys.stdout
        if out is None:                                      # windowed exe: no console
            here = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
            out = open(os.path.join(here, "ClassicMeleeRestored.log"), "a", encoding="utf-8")
        return cmr.main(sys.argv, out)
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)       # sharp text on scaled displays
    except (AttributeError, OSError):
        pass
    App().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
