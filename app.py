"""Image Search: find files on this PC by the text inside them."""
import multiprocessing as mp
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import filedialog, messagebox, ttk

import db
import indexer
import scan

LABELS = {"image": "Ảnh", "pdf": "PDF", "docx": "Word", "xlsx": "Excel", "csv": "CSV"}
PHASES = {"list": "Đang tìm file: {0}", "text": "Bước 1/2, đọc tài liệu: {0}/{1}",
          "ocr": "Bước 2/2, chuẩn bị đọc {1} ảnh…",
          "ocr_cpu": "Bước 2/2, đọc chữ trong ảnh bằng CPU: {0}/{1}",
          "ocr_gpu": "Bước 2/2, đọc chữ trong ảnh bằng GPU: {0}/{1}"}


def time_left(samples, total):
    """Text for the time left in this step, from recent (seconds, files done) samples."""
    (start, first), (end, last) = samples[0], samples[-1]
    if end - start < 3 or last == first:
        return "Đang tính thời gian còn lại…"
    seconds = (total - last) * (end - start) / (last - first)
    if seconds < 60:
        return "Còn dưới 1 phút"
    hours, minutes = divmod(round(seconds / 60), 60)
    return f"Còn khoảng {hours} giờ {minutes} phút" if hours else f"Còn khoảng {minutes} phút"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Image Search")
        self.geometry("1000x640")
        self.minsize(820, 520)
        self.worker = self.stop_event = self.events = None
        self.results = queue.Queue()
        self.search_id = 0
        db.connect().close()  # create the index before anything reads it
        self._build()
        self._show_count()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(150, self._poll)

    def _build(self):
        pad = {"padx": 6, "pady": 4}

        find = ttk.LabelFrame(self, text="Tìm kiếm", padding=4)
        find.pack(fill="x", padx=8, pady=(8, 4))
        find.columnconfigure(1, weight=1)
        ttk.Label(find, text="Từ cần tìm:", width=11).grid(row=0, column=0, sticky="w", **pad)
        self.query = ttk.Entry(find, font=("Segoe UI", 12))
        self.query.grid(row=0, column=1, sticky="ew", **pad)
        self.query.bind("<Return>", lambda _: self.search())
        self.query.focus()
        ttk.Button(find, text="Tìm", command=self.search).grid(row=0, column=2, **pad)
        ttk.Label(find, text="Tìm trong:").grid(row=1, column=0, sticky="w", **pad)
        options = ttk.Frame(find)
        options.grid(row=1, column=1, columnspan=2, sticky="w")
        self.in_names = tk.BooleanVar(value=True)
        self.in_content = tk.BooleanVar(value=True)
        self.exact = tk.BooleanVar()
        for text, var in (("Tên file", self.in_names), ("Nội dung trong file", self.in_content),
                          ("Khớp chính xác (đúng dấu, nguyên từ)", self.exact)):
            ttk.Checkbutton(options, text=text, variable=var).pack(side="left", **pad)
        self.find_kinds = self._kind_row(find, 2, "Loại file:")

        scan_box = ttk.LabelFrame(self, text="Quét file vào index", padding=4)
        scan_box.pack(fill="x", padx=8, pady=4)
        scan_box.columnconfigure(1, weight=1)
        ttk.Label(scan_box, text="Nơi quét:", width=11).grid(row=0, column=0, sticky="w", **pad)
        self.where = ttk.Entry(scan_box)
        self.where.insert(0, os.path.expanduser("~"))
        self.where.grid(row=0, column=1, sticky="ew", **pad)
        places = ttk.Frame(scan_box)
        places.grid(row=0, column=2)
        ttk.Button(places, text="Chọn thư mục…", command=self._browse).pack(side="left", **pad)
        ttk.Button(places, text="Toàn máy", command=self._whole_pc).pack(side="left", **pad)
        self.scan_kinds = self._kind_row(scan_box, 1, "Chỉ quét:")
        actions = ttk.Frame(scan_box)
        actions.grid(row=2, column=1, columnspan=2, sticky="w")
        self.scan_button = ttk.Button(actions, text="Quét", command=self._toggle_scan)
        self.scan_button.pack(side="left", **pad)
        self.admin = tk.BooleanVar(value=True)
        ttk.Checkbutton(actions, text="Dùng quyền admin để quét nhanh cả ổ đĩa", variable=self.admin
                        ).pack(side="left", **pad)
        ttk.Button(actions, text="Xóa index", command=self._clear).pack(side="left", **pad)

        middle = ttk.Frame(self, padding=(8, 0))
        middle.pack(fill="both", expand=True)
        self.table = ttk.Treeview(middle, columns=("name", "snippet", "folder"), show="headings")
        for column, text, width in (("name", "Tên file", 220), ("snippet", "Đoạn khớp", 460),
                                    ("folder", "Thư mục", 280)):
            self.table.heading(column, text=text, anchor="w")
            self.table.column(column, width=width, anchor="w")
        bar = ttk.Scrollbar(middle, command=self.table.yview)
        self.table.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<Double-1>", lambda e: self.table.identify_row(e.y) and self._open())
        self.table.bind("<Return>", lambda _: self._open())

        self.progress_row = ttk.Frame(self, padding=(14, 8, 14, 0))  # shown only during a scan
        self.time_left = ttk.Label(self.progress_row, width=30, anchor="e")
        self.time_left.pack(side="right")
        self.percent = ttk.Label(self.progress_row, width=5, anchor="e")
        self.percent.pack(side="right", padx=6)
        self.bar = ttk.Progressbar(self.progress_row)
        self.bar.pack(side="left", fill="x", expand=True)

        self.bottom = bottom = ttk.Frame(self, padding=8)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Mở file", command=self._open).pack(side="left", **pad)
        ttk.Button(bottom, text="Mở thư mục chứa file", command=self._reveal).pack(side="left", **pad)
        self.found = ttk.Label(bottom)
        self.found.pack(side="left", **pad)
        self.status = ttk.Label(bottom)
        self.status.pack(side="right", **pad)

    # --- options ---
    def _kind_row(self, parent, row, label):
        """A row of file-type ticks with "all". Returns {kind: BooleanVar}."""
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=6, pady=4)
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=1, columnspan=2, sticky="w")
        every = tk.BooleanVar(value=True)
        kinds = {kind: tk.BooleanVar(value=True) for kind in LABELS}

        def set_all():
            for var in kinds.values():
                var.set(every.get())

        def sync():
            every.set(all(var.get() for var in kinds.values()))

        ttk.Checkbutton(frame, text="Tất cả", variable=every, command=set_all).pack(side="left", padx=6)
        for kind, var in kinds.items():
            ttk.Checkbutton(frame, text=LABELS[kind], variable=var, command=sync).pack(side="left", padx=6)
        return kinds

    def _selected(self, kinds):
        chosen = [kind for kind, var in kinds.items() if var.get()]
        if not chosen:
            messagebox.showinfo("Image Search", "Hãy chọn ít nhất một loại file.")
        return chosen

    def _browse(self):
        folder = filedialog.askdirectory(initialdir=self.where.get().split(";")[0])
        if folder:
            self._set_where(os.path.normpath(folder))

    def _whole_pc(self):
        self._set_where("; ".join(scan.fixed_drives()))

    def _set_where(self, text):
        self.where.delete(0, "end")
        self.where.insert(0, text)

    # --- search ---
    def search(self):
        kinds = self._selected(self.find_kinds)
        if not kinds or not self.query.get().strip():
            return
        if not self.in_names.get() and not self.in_content.get():
            messagebox.showinfo("Image Search", "Hãy chọn tìm trong tên file, nội dung, hoặc cả hai.")
            return
        self.search_id += 1
        self.found["text"] = "Đang tìm…"
        threading.Thread(target=self._search, daemon=True,
                         args=(self.search_id, self.query.get(), kinds, self.exact.get(),
                               self.in_names.get(), self.in_content.get())).start()

    def _search(self, search_id, query, kinds, exact, names, content):
        try:
            con = db.connect()
            try:
                hits = db.search(con, query, kinds, exact, names=names, content=content)
            finally:
                con.close()
        except Exception as e:
            hits = e
        self.results.put((search_id, hits))

    def _show(self, hits):
        self.table.delete(*self.table.get_children())
        self.paths = {}
        if isinstance(hits, Exception):
            self.found["text"] = f"Lỗi khi tìm: {hits}"
            return
        for path, snippet in hits:
            folder, name = os.path.split(path)
            self.paths[self.table.insert("", "end", values=(name, snippet, folder))] = path
        self.found["text"] = f"{len(hits)} file" + (" (chỉ hiện 1000 file đầu)" if len(hits) == 1000 else "")

    def _selected_path(self):
        row = self.table.selection()
        return self.paths[row[0]] if row else None

    def _open(self):
        if path := self._selected_path():
            try:
                os.startfile(path)
            except OSError as e:
                messagebox.showerror("Image Search", f"Không mở được file:\n{e}")

    def _reveal(self):
        if path := self._selected_path():
            subprocess.Popen(f'explorer /select,"{path}"')

    # --- scan ---
    def _toggle_scan(self):
        if self.worker:
            self.stop_event.set()
            self.scan_button["state"] = "disabled"
            self.status["text"] = "Đang dừng…"
            self.time_left["text"] = ""
            return
        roots = [os.path.abspath(p.strip()) for p in self.where.get().split(";") if p.strip()]
        missing = [r for r in roots if not os.path.isdir(r)]
        if missing or not roots:
            messagebox.showerror("Image Search", "Không tìm thấy thư mục:\n" + "\n".join(missing))
            return
        kinds = self._selected(self.scan_kinds)
        if not kinds:
            return
        self.events, self.stop_event = mp.Queue(), mp.Event()
        self.worker = mp.Process(target=indexer.main, args=(
            str(db.DB_PATH), roots, kinds, self.admin.get(), self.winfo_id(), self.events, self.stop_event))
        self.worker.start()
        self.scan_button["text"] = "Dừng"
        self.status["text"] = "Bắt đầu quét…"
        self.phase = None
        self._progress("list", 0, 0)
        self.progress_row.pack(fill="x", before=self.bottom)

    def _progress(self, phase, done, total):
        if phase != self.phase:
            self.phase, self.samples = phase, deque()
            self.bar.stop()
            self.bar["mode"] = "determinate" if total else "indeterminate"
            if not total:  # the number of files is not known yet
                self.bar.start(15)
        if not total:
            self.percent["text"] = self.time_left["text"] = ""
            return
        now = time.monotonic()
        self.samples.append((now, done))
        while now - self.samples[0][0] > 60:  # recent speed only: files differ a lot in size
            self.samples.popleft()
        self.bar.configure(maximum=total, value=done)
        self.percent["text"] = f"{done * 100 // total}%"
        self.time_left["text"] = time_left(self.samples, total)

    def _clear(self):
        if self.worker:
            messagebox.showinfo("Image Search", "Hãy dừng quét trước khi xóa index.")
        elif messagebox.askyesno("Image Search", "Xóa toàn bộ index? File của bạn không bị ảnh hưởng, "
                                 "nhưng lần quét sau phải đọc lại từ đầu."):
            con = db.connect()
            db.clear(con)
            con.close()
            self._show([])
            self._show_count()

    def _show_count(self, prefix=""):
        con = db.connect()
        total, waiting, failed = con.execute(
            "SELECT count(*), ifnull(sum(state=?),0), ifnull(sum(state=?),0) FROM files",
            (db.PENDING_OCR, db.FAILED)).fetchone()
        con.close()
        text = f"{prefix}{total} file trong index"
        if waiting:
            text += f", {waiting} chờ đọc chữ"
        if failed:
            text += f", {failed} không đọc được"
        self.status["text"] = text

    def _poll(self):
        while not self.results.empty():
            search_id, hits = self.results.get()
            if search_id == self.search_id:  # ignore answers to an older query
                self._show(hits)
        if self.worker:
            event = None
            alive = self.worker.is_alive()
            try:
                while True:
                    event = self.events.get_nowait()
                    if event[0] not in PHASES:
                        break
            except queue.Empty:
                pass
            if event and event[0] in PHASES:
                if not self.stop_event.is_set():
                    self.status["text"] = PHASES[event[0]].format(*event[1:])
                    self._progress(*event)
            elif event or not alive:
                self.worker = None
                self.bar.stop()
                self.progress_row.pack_forget()
                self.scan_button.configure(text="Quét", state="normal")
                self._show_count({"done": "Quét xong. ", "stopped": "Đã dừng. "}.get(event and event[0], ""))
                if not event or event[0] == "error":
                    messagebox.showerror("Image Search", "Quét bị lỗi:\n"
                                         + (event[1] if event else "tiến trình quét dừng đột ngột"))
        self.after(150, self._poll)

    def _close(self):
        if self.worker:
            self.stop_event.set()  # the scan saves the files it is reading, then exits by itself
        self.destroy()


if __name__ == "__main__":
    mp.freeze_support()
    if sys.argv[1:2] == ["--mft"]:
        scan.mft_helper(sys.argv[2], sys.argv[3:])
    else:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        App().mainloop()
