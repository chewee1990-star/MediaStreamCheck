import json
import os
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import requests

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv"}

CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), "MediaStreamChecker"
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
ALL_SERVICES = "All services"


class MediaStreamCheckerApp:

    def __init__(self, root):
        self.root = root
        self.root.title("Local Media Streaming Availability Checker")
        self.root.geometry("980x580")
        self.root.minsize(800, 480)

        self.all_results = []
        self.search_cache = {}
        self.provider_cache = {}
        self.scan_thread = None
        self.cancel_event = threading.Event()
        self.auth_error_shown = False
        self.config = self._load_config()
        self._build_ui()
        self.api_key_var.trace_add("write", self._on_setting_changed)
        self.region_var.trace_add("write", self._on_setting_changed)

    def _build_ui(self):
        # --- Top Configuration Frame ---
        config_frame = ttk.LabelFrame(
            self.root, text="Settings & Folder Selection", padding=10
        )
        config_frame.pack(fill="x", padx=12, pady=(10, 5))

        # Row 0: Folder selection
        ttk.Label(config_frame, text="Media Folder:").grid(
            row=0, column=0, sticky="w", pady=4
        )
        self.folder_var = tk.StringVar()
        self.folder_entry = ttk.Entry(
            config_frame, textvariable=self.folder_var, width=65
        )
        self.folder_entry.grid(row=0, column=1, padx=6, pady=4, sticky="ew")

        self.browse_btn = ttk.Button(
            config_frame, text="Browse Folder...", command=self.browse_folder
        )
        self.browse_btn.grid(row=0, column=2, padx=4, pady=4)

        # Row 1: API Key & Region
        ttk.Label(config_frame, text="TMDb API Key:").grid(
            row=1, column=0, sticky="w", pady=4
        )
        self.api_key_var = tk.StringVar(value=self.config.get("api_key", ""))
        self.api_entry = ttk.Entry(
            config_frame, textvariable=self.api_key_var, width=35, show="*"
        )
        self.api_entry.grid(row=1, column=1, padx=6, pady=4, sticky="w")

        region_frame = ttk.Frame(config_frame)
        region_frame.grid(row=1, column=1, sticky="e", padx=6)
        ttk.Label(region_frame, text="Region:").pack(side="left", padx=(0, 4))
        saved_region = self.config.get("region", "GB")
        if saved_region not in ("GB", "US", "CA", "AU", "IE", "DE", "FR"):
            saved_region = "GB"
        self.region_var = tk.StringVar(value=saved_region)
        region_combo = ttk.Combobox(
            region_frame,
            textvariable=self.region_var,
            values=["GB", "US", "CA", "AU", "IE", "DE", "FR"],
            width=5,
            state="readonly",
        )
        region_combo.pack(side="left")

        # Scan Button
        self.scan_btn = ttk.Button(
            config_frame, text="Scan & Check", command=self.start_scan
        )
        self.scan_btn.grid(row=1, column=2, padx=4, pady=4, sticky="ew")

        # Row 2: Remember / forget saved API key
        remember = self.config.get("remember_key", True)
        self.remember_key_var = tk.BooleanVar(
            value=str(remember).lower() not in ("false", "0", "no")
        )
        ttk.Checkbutton(
            config_frame,
            text="Remember API key",
            variable=self.remember_key_var,
            command=self.on_remember_key_changed,
        ).grid(row=2, column=1, sticky="w", padx=6, pady=(2, 2))
        ttk.Button(
            config_frame, text="Forget Saved Key", command=self.forget_saved_key
        ).grid(row=2, column=2, padx=4, pady=(2, 2), sticky="ew")

        config_frame.columnconfigure(1, weight=1)

        # --- Filter & Status Bar ---
        control_frame = ttk.Frame(self.root, padding=(12, 4))
        control_frame.pack(fill="x")

        self.only_streaming_var = tk.BooleanVar(value=True)
        self.filter_chk = ttk.Checkbutton(
            control_frame,
            text="Only streaming",
            variable=self.only_streaming_var,
            command=self.refresh_table,
        )
        self.filter_chk.grid(row=0, column=0, sticky="w")

        ttk.Label(control_frame, text="Service:").grid(
            row=0, column=1, padx=(16, 4), sticky="w"
        )
        self.service_var = tk.StringVar(value=ALL_SERVICES)
        self.service_combo = ttk.Combobox(
            control_frame,
            textvariable=self.service_var,
            values=[ALL_SERVICES],
            width=22,
            state="readonly",
        )
        self.service_combo.grid(row=0, column=2, padx=(0, 8))
        self.service_combo.bind("<<ComboboxSelected>>", self.on_service_selected)

        self.clear_btn = ttk.Button(
            control_frame, text="Clear Results", command=self.clear_results
        )
        self.clear_btn.grid(row=0, column=3, padx=(0, 8))

        self.status_var = tk.StringVar(
            value="Select a folder and enter your TMDb API key to begin."
        )
        ttk.Label(
            control_frame, textvariable=self.status_var, foreground="#555555"
        ).grid(row=0, column=4, sticky="e")
        control_frame.columnconfigure(4, weight=1)

        # --- Progress Bar ---
        self.progress = ttk.Progressbar(self.root, mode="determinate")
        self.progress.pack(fill="x", padx=12, pady=(2, 8))

        # --- Results Table (Treeview) ---
        table_frame = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        table_frame.pack(fill="both", expand=True)

        columns = ("filepath", "title", "type", "providers")
        self.tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", selectmode="browse"
        )
        self.tree.heading("filepath", text="File Path")
        self.tree.heading("title", text="Matched Title")
        self.tree.heading("type", text="Type")
        self.tree.heading("providers", text="Available Streaming Services")

        self.tree.column("filepath", width=360, anchor="w")
        self.tree.column("title", width=180, anchor="w")
        self.tree.column("type", width=80, anchor="center")
        self.tree.column("providers", width=300, anchor="w")

        scrollbar = ttk.Scrollbar(
            table_frame, orient="vertical", command=self.tree.yview
        )
        hscrollbar = ttk.Scrollbar(
            table_frame, orient="horizontal", command=self.tree.xview
        )
        self.tree.configure(
            yscrollcommand=scrollbar.set, xscrollcommand=hscrollbar.set
        )
        self.tree.tag_configure("no_match", foreground="#888888")

        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        hscrollbar.grid(row=1, column=0, sticky="ew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

    def browse_folder(self):
        folder_selected = filedialog.askdirectory(
            title="Select Local Media Folder"
        )
        if folder_selected:
            self.folder_var.set(folder_selected)

    # --- Saved settings ---

    @staticmethod
    def _load_config():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as config_file:
                data = json.load(config_file)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_config(self, data):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_PATH, "w", encoding="utf-8") as config_file:
                json.dump(data, config_file, indent=2)
        except OSError as exc:
            self.status_var.set(f"Could not save settings: {exc}")

    def save_config(self):
        if not self.remember_key_var.get():
            return
        data = self._load_config()
        data.update(
            {
                "api_key": self.api_key_var.get().strip(),
                "region": self.region_var.get(),
                "remember_key": True,
            }
        )
        self._write_config(data)

    def _on_setting_changed(self, *_args):
        self.save_config()

    def on_remember_key_changed(self):
        data = self._load_config()
        if self.remember_key_var.get():
            self.save_config()
            self.status_var.set("API key will be remembered between uses.")
        else:
            data.update({"api_key": "", "remember_key": False})
            self._write_config(data)
            self.status_var.set("API key will not be saved between uses.")

    def forget_saved_key(self):
        data = self._load_config()
        data.update({"api_key": "", "remember_key": False})
        self.remember_key_var.set(False)
        self.api_key_var.set("")
        self._write_config(data)
        self.status_var.set("Saved API key cleared.")

    # --- Results filtering ---

    def update_service_filter(self):
        services = set()
        for row in self.all_results:
            services.update(row.get("provider_names", []))

        selected = self.service_var.get()
        values = [ALL_SERVICES] + sorted(services)
        self.service_combo.configure(values=values)
        if selected not in values:
            self.service_var.set(ALL_SERVICES)

    def on_service_selected(self, _event=None):
        self.refresh_table()

    def clear_results(self):
        if self.scan_thread and self.scan_thread.is_alive():
            return
        self.all_results = []
        self.search_cache = {}
        self.provider_cache = {}
        self.progress.configure(value=0)
        self.service_var.set(ALL_SERVICES)
        self.update_service_filter()
        self.refresh_table()
        self.status_var.set("Results cleared.")

    def clean_media_filename(self, filename):
        name, _ = os.path.splitext(filename)

        year_match = re.search(r"\b(19\d{2}|20\d{2})\b", name)
        year = year_match.group(1) if year_match else None

        tv_match = re.search(r"(.+?)[sS](\d{2})[eE](\d{2})", name)
        if not tv_match:
            tv_match = re.search(r"(.+?)(\d{1,2})[xX](\d{2})", name)

        if tv_match:
            title = tv_match.group(1)
            media_type = "tv"
            # Series names sometimes carry the first-air year ("Doctor Who 2005").
            without_year = re.sub(r"\b(?:19|20)\d{2}\b", " ", title)
            if without_year.strip(" ._-"):
                title = without_year
        else:
            media_type = "movie"
            title = re.split(
                r"\b(?:19|20)\d{2}\b|1080p|720p|2160p|UHD|BluRay|BRRip|WEB-DL|WEBRip|HDRip|x264|x265|HDTV|EXTENDED|PROPER|REPACK",
                name,
                flags=re.IGNORECASE,
            )[0]

        clean_title = re.sub(r"[._]+", " ", title)
        clean_title = re.sub(r"\s+", " ", clean_title).strip(" -[]()")
        return clean_title, media_type, year

    def collect_media_files(self, folder):
        files = []
        for root_dir, _dirs, filenames in os.walk(folder):
            for filename in filenames:
                if os.path.splitext(filename)[1].lower() in VIDEO_EXTENSIONS:
                    files.append(os.path.join(root_dir, filename))
        return sorted(files)

    def validate_api_key(self, api_key):
        response = requests.get(
            "https://api.themoviedb.org/3/configuration",
            params={"api_key": api_key},
            timeout=15,
        )
        return response.status_code == 200

    def search_tmdb(self, api_key, title, media_type, year=None):
        url = f"https://api.themoviedb.org/3/search/{media_type}"
        params = {"api_key": api_key, "query": title, "include_adult": "false"}
        if year and media_type == "movie":
            params["year"] = year

        response = requests.get(url, params=params, timeout=15)
        response.raise_for_status()
        results = response.json().get("results", [])

        # A wrong year in a filename shouldn't hide an otherwise good match.
        if not results and year and media_type == "movie":
            params.pop("year", None)
            response = requests.get(url, params=params, timeout=15)
            response.raise_for_status()
            results = response.json().get("results", [])

        if not results:
            return None

        best = results[0]
        release_date = best.get("release_date") or best.get("first_air_date") or ""
        return {
            "id": best.get("id"),
            "title": best.get("title") or best.get("name") or title,
            "year": release_date[:4],
        }

    def get_watch_providers(self, api_key, media_type, tmdb_id, region):
        url = f"https://api.themoviedb.org/3/{media_type}/{tmdb_id}/watch/providers"
        response = requests.get(url, params={"api_key": api_key}, timeout=15)
        response.raise_for_status()

        regional = response.json().get("results", {}).get(region.upper(), {})
        descriptions = []
        all_names = set()
        streaming = False
        categories = (
            ("flatrate", "Subscription", True),
            ("free", "Free", True),
            ("ads", "Free with ads", True),
            ("rent", "Rent", False),
            ("buy", "Buy", False),
        )
        for key, label, counts_as_streaming in categories:
            names = [
                provider.get("provider_name", "")
                for provider in regional.get(key, [])
                if provider.get("provider_name")
            ]
            if names:
                unique_names = list(dict.fromkeys(names))
                all_names.update(unique_names)
                descriptions.append(f"{label}: {', '.join(unique_names)}")
                if counts_as_streaming:
                    streaming = True

        if not descriptions:
            return {
                "description": "Not available in this region",
                "streaming": False,
                "names": [],
            }
        return {
            "description": "; ".join(descriptions),
            "streaming": streaming,
            "names": sorted(all_names),
        }

    # --- UI helpers ---

    def _on_ui(self, func, *args):
        self.root.after(0, func, *args)

    def _set_progress(self, current, total):
        self.progress.configure(value=current)
        self.status_var.set(f"Checked {current} of {total} file(s)...")

    def _add_result(self, row):
        self.all_results.append(row)
        self.update_service_filter()
        self.refresh_table()

    def _set_status(self, text):
        self.status_var.set(text)

    def _show_error(self, title, message):
        messagebox.showerror(title, message)

    def _finish_scan(self, cancelled=False):
        self.scan_btn.configure(text="Scan & Check", command=self.start_scan)
        self.clear_btn.configure(state="normal")
        checked = len(self.all_results)
        streaming = sum(1 for row in self.all_results if row["on_streaming"])
        if cancelled:
            self.status_var.set(
                f"Scan cancelled. Checked {checked} file(s); {streaming} on streaming."
            )
        else:
            self.status_var.set(
                f"Done. Checked {checked} file(s); {streaming} currently on streaming."
            )

    def refresh_table(self):
        for item in self.tree.get_children():
            self.tree.delete(item)

        only_streaming = self.only_streaming_var.get()
        service = self.service_var.get()
        for row in self.all_results:
            if only_streaming and not row["on_streaming"]:
                continue
            if service != ALL_SERVICES and service not in row.get("provider_names", []):
                continue
            self.tree.insert(
                "",
                "end",
                values=(
                    row["filepath"],
                    row["matched"] or row["title"],
                    row["type"],
                    row["providers"],
                ),
                tags=("no_match",) if not row["matched"] else (),
            )

    # --- Scanning ---

    def start_scan(self):
        folder = self.folder_var.get().strip()
        api_key = self.api_key_var.get().strip()
        region = self.region_var.get().strip().upper() or "GB"

        if not folder or not os.path.isdir(folder):
            messagebox.showwarning("Media folder", "Please choose a valid media folder.")
            return
        if not api_key:
            messagebox.showwarning(
                "TMDb API key",
                "Enter a TMDb API key (v3 auth) to look up titles and streaming providers.",
            )
            return
        if self.scan_thread and self.scan_thread.is_alive():
            return

        self.all_results = []
        self.search_cache = {}
        self.provider_cache = {}
        self.auth_error_shown = False
        self.cancel_event.clear()
        self.service_var.set(ALL_SERVICES)
        self.update_service_filter()
        self.refresh_table()
        self.progress.configure(value=0)
        self.scan_btn.configure(text="Cancel Scan", command=self.stop_scan)
        self.clear_btn.configure(state="disabled")
        self.status_var.set("Validating TMDb API key...")

        self.scan_thread = threading.Thread(
            target=self.scan_worker,
            args=(folder, api_key, region),
            daemon=True,
        )
        self.scan_thread.start()

    def stop_scan(self):
        self.cancel_event.set()
        self._set_status("Cancelling scan...")

    def scan_worker(self, folder, api_key, region):
        try:
            try:
                valid_key = self.validate_api_key(api_key)
            except requests.RequestException as exc:
                self._on_ui(
                    self._show_error, "Connection error", f"Could not reach TMDb:\n{exc}"
                )
                self._on_ui(self._finish_scan, True)
                return

            if not valid_key:
                self._on_ui(
                    self._show_error,
                    "Invalid API key",
                    "TMDb rejected the API key. Check the key and try again.",
                )
                self._on_ui(self._finish_scan, True)
                return

            files = self.collect_media_files(folder)
            total = len(files)
            if total == 0:
                self._on_ui(self._set_status, "No video files found in the selected folder.")
                self._on_ui(self._finish_scan)
                return

            for index, filepath in enumerate(files, start=1):
                if self.cancel_event.is_set():
                    break

                title, media_type, year = self.clean_media_filename(
                    os.path.basename(filepath)
                )
                row = {
                    "filepath": filepath,
                    "title": title or os.path.basename(filepath),
                    "matched": "",
                    "type": "TV" if media_type == "tv" else "Film",
                    "providers": "Searching...",
                    "provider_names": [],
                    "on_streaming": False,
                }

                try:
                    search_key = (title.lower(), media_type, year)
                    if search_key in self.search_cache:
                        match = self.search_cache[search_key]
                    else:
                        match = self.search_tmdb(
                            api_key,
                            title,
                            media_type,
                            year if media_type == "movie" else None,
                        )
                        self.search_cache[search_key] = match

                    if not match or not match.get("id"):
                        row["providers"] = "No TMDb match found"
                    else:
                        matched = match["title"]
                        if match["year"]:
                            matched += f" ({match['year']})"
                        row["matched"] = matched

                        provider_key = (media_type, match["id"])
                        if provider_key in self.provider_cache:
                            provider_info = self.provider_cache[provider_key]
                        else:
                            provider_info = self.get_watch_providers(
                                api_key, media_type, match["id"], region
                            )
                            self.provider_cache[provider_key] = provider_info
                        row["providers"] = provider_info["description"]
                        row["provider_names"] = provider_info["names"]
                        row["on_streaming"] = provider_info["streaming"]

                except requests.HTTPError as exc:
                    status_code = exc.response.status_code if exc.response is not None else "?"
                    row["providers"] = f"TMDb error ({status_code})"
                    if str(status_code) == "401" and not self.auth_error_shown:
                        self.auth_error_shown = True
                        self._on_ui(
                            self._show_error,
                            "Invalid API key",
                            "TMDb rejected the API key. Scan stopped.",
                        )
                        self._on_ui(self._add_result, row)
                        self._on_ui(self._set_progress, index, total)
                        break
                except requests.RequestException:
                    row["providers"] = "Network error"

                self._on_ui(self._add_result, row)
                self._on_ui(self._set_progress, index, total)

            self._on_ui(self._finish_scan, self.cancel_event.is_set())
        except Exception as exc:  # keep the UI responsive on unexpected errors
            self._on_ui(self._show_error, "Scan failed", str(exc))
            self._on_ui(self._finish_scan, True)


if __name__ == "__main__":
    root = tk.Tk()
    app = MediaStreamCheckerApp(root)
    root.mainloop()