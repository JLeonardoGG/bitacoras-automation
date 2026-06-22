from __future__ import annotations

import argparse
import json
import shutil
import socket
import threading
import traceback
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from corrector import (
    BASE_DIR,
    analyze_service_coverage,
    apply_text_review_decisions,
    collect_unknown_texts,
    delete_extra_raw_files,
    ensure_workspace_structure,
    finalize_week,
    list_extra_raw_files,
    list_service_files,
    list_input_files,
    load_rules,
    preview_week_finalization,
    process_many,
    save_rules,
)


HOST = "127.0.0.1"
DEFAULT_PORT = 18765
HISTORY_PATH = BASE_DIR / "historial_bitacoras.json"
ERROR_LOG_PATH = BASE_DIR / "corrector_app.log"


class BitacoraHandler(BaseHTTPRequestHandler):
    server_version = "BitacoraCorrector/1.0"

    def do_HEAD(self) -> None:
        path = urlparse(self.path).path
        if path in {"/", "/api/health", "/api/files", "/api/rules", "/api/history", "/api/review-texts", "/api/coverage", "/api/service-file", "/api/folders", "/api/week-preview", "/api/week-finalize", "/api/extra-raw"}:
            self.send_response(HTTPStatus.OK)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        self.send_response(HTTPStatus.NOT_FOUND)
        self.end_headers()

    def do_GET(self) -> None:
        try:
            self._do_GET()
        except Exception as exc:  # noqa: BLE001 - local app should show actionable failures.
            self._send_exception(exc)

    def _do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            self._send_html(INDEX_HTML)
            return
        if path == "/api/health":
            self._send_json({"status": "ok", "folders": ensure_workspace_structure()})
            return
        if path == "/api/files":
            self._send_json({"files": list_input_files()})
            return
        if path == "/api/rules":
            self._send_json(load_rules())
            return
        if path == "/api/history":
            self._send_json({"history": _load_history()[-80:]})
            return
        if path == "/api/review-texts":
            self._send_json({"unknown_texts": collect_unknown_texts()})
            return
        if path == "/api/coverage":
            self._send_json(analyze_service_coverage())
            return
        if path == "/api/extra-raw":
            self._send_json({"extra_raw": list_extra_raw_files()})
            return
        if path == "/api/service-file":
            rules = load_rules()
            self._send_json({"path": rules.get("solicitudes", {}).get("archivo", "")})
            return
        if path == "/api/folders":
            self._send_json({"folders": ensure_workspace_structure(), "service_files": list_service_files()})
            return
        self._send_json({"error": "Ruta no encontrada."}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        try:
            self._do_POST()
        except Exception as exc:  # noqa: BLE001 - local app should show actionable failures.
            self._send_exception(exc)

    def _do_POST(self) -> None:
        path = urlparse(self.path).path
        payload = self._read_json()

        if path == "/api/process":
            files = payload.get("files") or []
            available_files = list_input_files()
            allowed_files = {item["name"] for item in available_files if item.get("can_process", True)}
            if payload.get("all"):
                files = [item["name"] for item in available_files if item.get("can_process", True) and not item.get("output_exists", False)]
            if not isinstance(files, list):
                self._send_json({"error": "La lista de archivos no es válida."}, HTTPStatus.BAD_REQUEST)
                return
            files = [str(item) for item in files if str(item) in allowed_files]
            if not files:
                self._send_json({"error": "No hay archivos válidos para procesar. Revisa si están marcados como de más."}, HTTPStatus.BAD_REQUEST)
                return

            results = process_many(files)
            _append_history(results)
            self._send_json(
                {
                    "results": results,
                    "files": list_input_files(),
                    "history": _load_history()[-80:],
                    "unknown_texts": collect_unknown_texts(),
                    "coverage": analyze_service_coverage(),
                }
            )
            return

        if path == "/api/review-texts":
            files = payload.get("files")
            if files is not None and not isinstance(files, list):
                self._send_json({"error": "La lista de archivos no es válida."}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"unknown_texts": collect_unknown_texts(files)})
            return

        if path == "/api/text-decisions":
            decisions = payload.get("decisions") or []
            if not isinstance(decisions, list):
                self._send_json({"error": "Las decisiones no son válidas."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                rules = apply_text_review_decisions(decisions)
            except Exception as exc:  # noqa: BLE001 - visible in local UI.
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"rules": rules, "unknown_texts": collect_unknown_texts()})
            return

        if path == "/api/coverage":
            self._send_json(analyze_service_coverage())
            return

        if path == "/api/extra-raw":
            result = delete_extra_raw_files()
            _append_history(
                [
                    {
                        "input": "Crudos de más",
                        "status": result["status"],
                        "output": None,
                        "changes": [f"{result['deleted_count']} archivo(s) eliminado(s) de BITACORAS CRUDAS."],
                        "error": None if result["status"] == "ok" else "Algunos archivos no se pudieron eliminar.",
                    }
                ]
            )
            self._send_json(
                {
                    "result": result,
                    "files": list_input_files(),
                    "coverage": analyze_service_coverage(),
                    "history": _load_history()[-80:],
                }
            )
            return

        if path == "/api/week-preview":
            try:
                preview = preview_week_finalization(
                    str(payload.get("start_date", "")),
                    str(payload.get("end_date", "")),
                    str(payload.get("folder_name", "")).strip() or None,
                )
            except Exception as exc:  # noqa: BLE001 - visible in local UI.
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json(preview)
            return

        if path == "/api/week-finalize":
            try:
                result = finalize_week(
                    str(payload.get("start_date", "")),
                    str(payload.get("end_date", "")),
                    str(payload.get("folder_name", "")).strip() or None,
                )
            except Exception as exc:  # noqa: BLE001 - visible in local UI.
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            _append_history([{"input": result.get("folder_name", "Semana"), "status": result.get("status"), "output": result.get("final_folder"), "changes": [result.get("error") or "Semana finalizada"], "error": result.get("error")}])
            self._send_json(
                {
                    "result": result,
                    "files": list_input_files(),
                    "coverage": analyze_service_coverage(),
                    "history": _load_history()[-80:],
                    "service_files": list_service_files(),
                }
            )
            return

        if path == "/api/service-file":
            file_path = str(payload.get("path", "")).strip()
            if not file_path:
                self._send_json({"error": "Escribe la ruta del archivo DT."}, HTTPStatus.BAD_REQUEST)
                return
            if not file_path.lower().endswith(".xlsx"):
                self._send_json({"error": "El archivo DT debe ser .xlsx."}, HTTPStatus.BAD_REQUEST)
                return
            if not Path(file_path).exists():
                self._send_json({"error": "No se encontró ese archivo DT."}, HTTPStatus.BAD_REQUEST)
                return

            rules = load_rules()
            source_path = Path(file_path)
            folders = ensure_workspace_structure(rules)
            target_dir = Path(folders["dt_semanal"])
            target_path = source_path
            if source_path.parent.resolve() != target_dir.resolve():
                target_path = target_dir / source_path.name
                shutil.copy2(source_path, target_path)
            target_path.touch()
            rules.setdefault("solicitudes", {})["archivo"] = str(target_path)
            try:
                rules = save_rules(rules)
            except Exception as exc:  # noqa: BLE001 - visible in local UI.
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json(
                {
                    "rules": rules,
                    "coverage": analyze_service_coverage(rules),
                    "files": list_input_files(rules),
                    "folders": ensure_workspace_structure(rules),
                    "service_files": list_service_files(rules),
                }
            )
            return

        if path == "/api/rules":
            try:
                rules = save_rules(payload)
            except Exception as exc:  # noqa: BLE001 - visible in local UI.
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json(rules)
            return

        self._send_json({"error": "Ruta no encontrada."}, HTTPStatus.NOT_FOUND)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib signature.
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{timestamp}] {self.address_string()} {format % args}")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def _send_html(self, body: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _send_json(self, payload: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _send_exception(self, exc: Exception) -> None:
        _append_error_log(self.path, exc)
        try:
            self._send_json({"error": f"Error interno del servidor local: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
        except Exception:
            pass


def _load_history() -> list[dict]:
    if not HISTORY_PATH.exists():
        return []
    try:
        with HISTORY_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _append_history(results: list[dict]) -> None:
    history = _load_history()
    timestamp = datetime.now().isoformat(timespec="seconds")
    for result in results:
        history.append({"timestamp": timestamp, **result})
    history = history[-250:]
    with HISTORY_PATH.open("w", encoding="utf-8") as handle:
        json.dump(history, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _append_error_log(path: str, exc: Exception) -> None:
    timestamp = datetime.now().isoformat(timespec="seconds")
    with ERROR_LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(f"\n[{timestamp}] {path}\n")
        handle.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))


def _find_available_port(start_port: int) -> int:
    for port in range(start_port, start_port + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex((HOST, port)) != 0:
                return port
    raise RuntimeError("No se encontró un puerto local disponible.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Corrector local de bitácoras.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--open", action="store_true", help="Abrir la app en el navegador.")
    args = parser.parse_args()

    port = _find_available_port(args.port)
    url = f"http://{HOST}:{port}"
    server = ThreadingHTTPServer((HOST, port), BitacoraHandler)

    if args.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    print("")
    print("Corrector Local De Bitácoras")
    print(f"App: {url}")
    print("Presiona Ctrl+C para cerrar.")
    print("")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando corrector...")
    finally:
        server.server_close()


INDEX_HTML = r"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Corrector Local De Bitácoras</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f7f4;
      --panel: #ffffff;
      --line: #d9ded5;
      --text: #1f2a24;
      --muted: #66736b;
      --accent: #1f7a5a;
      --accent-dark: #155d44;
      --danger: #b42318;
      --warn: #9a6700;
      --ok: #067647;
      --shadow: 0 10px 28px rgba(31, 42, 36, 0.08);
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
    }

    header {
      border-bottom: 1px solid var(--line);
      background: rgba(255, 255, 255, 0.88);
      position: sticky;
      top: 0;
      z-index: 2;
      backdrop-filter: blur(14px);
    }

    .topbar {
      max-width: 1180px;
      margin: 0 auto;
      min-height: 72px;
      padding: 14px 22px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }

    h1 {
      margin: 0;
      font-size: 22px;
      font-weight: 750;
      letter-spacing: 0;
    }

    .path {
      margin-top: 3px;
      color: var(--muted);
      font-size: 13px;
      word-break: break-word;
    }

	    main {
	      max-width: 1180px;
	      margin: 0 auto;
	      padding: 22px;
	      display: grid;
	      grid-template-columns: 1fr;
	      gap: 18px;
	    }

    .main-stack {
      display: grid;
      gap: 18px;
      align-content: start;
      min-width: 0;
    }

    section {
      background: var(--panel);
      border: 1px solid var(--line);
      box-shadow: var(--shadow);
      border-radius: 8px;
      min-width: 0;
    }

    .section-head {
      padding: 16px 16px 12px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      border-bottom: 1px solid var(--line);
    }

    h2 {
      margin: 0;
      font-size: 16px;
      font-weight: 720;
      letter-spacing: 0;
    }

    .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      justify-content: flex-end;
    }

    button {
      border: 1px solid var(--line);
      background: #fff;
      color: var(--text);
      min-height: 36px;
      padding: 0 12px;
      border-radius: 6px;
      font: inherit;
      font-size: 14px;
      cursor: pointer;
    }

    button.primary {
      background: var(--accent);
      color: #fff;
      border-color: var(--accent);
      font-weight: 680;
    }

	    button.primary:hover { background: var(--accent-dark); }
	    button.danger {
	      background: var(--danger);
	      color: #fff;
	      border-color: var(--danger);
	      font-weight: 680;
	    }
	    button.danger:disabled {
	      background: #fff;
	      color: var(--muted);
	      border-color: var(--line);
	    }
	    button:hover { border-color: #aeb9b1; }
	    button:disabled { cursor: not-allowed; opacity: 0.55; }

    .table-wrap {
      overflow: auto;
      max-height: calc(100vh - 230px);
    }

    table {
      width: 100%;
      border-collapse: collapse;
      min-width: 720px;
    }

    th, td {
      border-bottom: 1px solid var(--line);
      padding: 10px 12px;
      text-align: left;
      vertical-align: middle;
      font-size: 14px;
    }

    th {
      background: #f1f4ef;
      color: #39443d;
      font-size: 12px;
      text-transform: uppercase;
      font-weight: 760;
      position: sticky;
      top: 0;
      z-index: 1;
    }

    td.file-name {
      max-width: 340px;
      word-break: break-word;
      font-weight: 650;
    }

    td.output-name {
      max-width: 320px;
      word-break: break-word;
      color: var(--muted);
    }

    .pill {
      display: inline-flex;
      align-items: center;
      min-height: 24px;
      border-radius: 999px;
      padding: 0 8px;
      font-size: 12px;
      font-weight: 700;
      border: 1px solid var(--line);
      white-space: nowrap;
    }

    .pill.ok { color: var(--ok); background: #ecfdf3; border-color: #abefc6; }
    .pill.warn { color: var(--warn); background: #fffaeb; border-color: #fedf89; }
    .pill.err { color: var(--danger); background: #fef3f2; border-color: #fecdca; }

	    .side {
	      display: grid;
	      grid-template-columns: repeat(2, minmax(0, 1fr));
	      gap: 18px;
	      align-content: start;
	    }

    .body {
      padding: 14px 16px 16px;
    }

    .rules {
      display: grid;
      gap: 10px;
    }

    .rule-row,
    .review-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 36px;
      gap: 8px;
    }

    .review-row {
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px;
      background: #fbfcfa;
    }

    .review-meta {
      color: var(--muted);
      font-size: 12px;
      margin-top: 4px;
    }

    .summary-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 8px;
      margin-bottom: 12px;
    }

	    .inline-form {
	      display: grid;
	      grid-template-columns: minmax(0, 1fr) auto;
	      gap: 8px;
	      margin-bottom: 12px;
	    }

	    .week-form {
	      display: grid;
	      grid-template-columns: repeat(2, minmax(0, 1fr));
	      gap: 8px;
	      align-items: end;
	      margin: 14px 0 12px;
	    }

	    .week-form .field:nth-child(3) {
	      grid-column: 1 / -1;
	    }

	    .week-form button {
	      width: 100%;
	    }

	    .field {
	      display: grid;
	      gap: 5px;
	      min-width: 0;
	    }

	    .field span {
	      color: var(--muted);
	      font-size: 12px;
	      font-weight: 700;
	    }

    .metric {
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px;
      background: #fbfcfa;
    }

    .metric strong {
      display: block;
      font-size: 22px;
      line-height: 1;
      margin-bottom: 4px;
    }

    .metric span {
      color: var(--muted);
      font-size: 12px;
    }

    .mini-table {
      width: 100%;
      min-width: 0;
      margin-top: 8px;
    }

    .mini-table th,
    .mini-table td {
      font-size: 12px;
      padding: 8px;
    }

	    input[type="text"],
	    input[type="date"] {
	      width: 100%;
	      min-height: 36px;
	      border: 1px solid var(--line);
	      border-radius: 6px;
      padding: 7px 9px;
      font: inherit;
      font-size: 13px;
      color: var(--text);
	      background: #fff;
	    }

	    .service-files {
	      display: grid;
	      gap: 6px;
	      margin: 8px 0 12px;
	    }

	    .service-file {
	      display: flex;
	      justify-content: space-between;
	      gap: 8px;
	      border: 1px solid var(--line);
	      border-radius: 8px;
	      padding: 8px 10px;
	      background: #fbfcfa;
	      font-size: 12px;
	    }

	    .week-preview {
	      display: grid;
	      gap: 10px;
	    }

	    .week-details {
	      display: grid;
	      grid-template-columns: repeat(3, minmax(0, 1fr));
	      gap: 8px;
	    }

	    .detail-box {
	      border: 1px solid var(--line);
	      border-radius: 8px;
	      padding: 10px;
	      background: #fbfcfa;
	      min-width: 0;
	    }

	    .detail-box strong {
	      display: block;
	      margin-bottom: 6px;
	      font-size: 13px;
	    }

    input[type="checkbox"] {
      width: 16px;
      height: 16px;
      accent-color: var(--accent);
    }

    .log {
      display: grid;
      gap: 10px;
      max-height: 340px;
      overflow: auto;
    }

    .log-item {
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px;
      background: #fbfcfa;
      font-size: 13px;
    }

    .log-title {
      display: flex;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 6px;
      font-weight: 720;
    }

    .log ul {
      margin: 8px 0 0;
      padding-left: 18px;
      color: var(--muted);
    }

    .empty {
      padding: 34px 16px;
      text-align: center;
      color: var(--muted);
    }

	    .status {
	      min-height: 20px;
	      color: var(--muted);
	      font-size: 13px;
	      padding: 8px 0 0;
	    }

	    .workflow-status {
	      border: 1px solid #b9dfce;
	      background: #effaf4;
	      color: #155d44;
	      border-radius: 8px;
	      padding: 12px;
	      font-weight: 720;
	      margin-bottom: 12px;
	    }

	    .step-list {
	      display: grid;
	      gap: 12px;
	    }

	    .step-card {
	      display: grid;
	      grid-template-columns: 42px minmax(0, 1fr);
	      gap: 12px;
	      border: 1px solid var(--line);
	      border-radius: 8px;
	      padding: 12px;
	      background: #fbfcfa;
	    }

	    .step-card.active {
	      border-color: #7ac7a7;
	      box-shadow: 0 0 0 3px rgba(31, 122, 90, 0.10);
	      background: #ffffff;
	    }

	    .step-card.done {
	      border-color: #abefc6;
	      background: #f6fef9;
	    }

	    .step-card.blocked {
	      border-color: #fedf89;
	      background: #fffaf0;
	    }

	    .step-number {
	      width: 34px;
	      height: 34px;
	      border-radius: 999px;
	      display: grid;
	      place-items: center;
	      background: #edf2ee;
	      color: #34443b;
	      font-weight: 780;
	    }

	    .step-card.done .step-number,
	    .step-card.active .step-number {
	      background: var(--accent);
	      color: #fff;
	    }

	    .step-content {
	      min-width: 0;
	    }

	    .step-title {
	      display: flex;
	      align-items: center;
	      justify-content: space-between;
	      gap: 10px;
	      margin-bottom: 6px;
	    }

	    .step-title h2 {
	      font-size: 17px;
	    }

	    .step-summary {
	      color: var(--muted);
	      font-size: 13px;
	      margin-bottom: 10px;
	    }

	    .action-row {
	      display: flex;
	      flex-wrap: wrap;
	      gap: 8px;
	      align-items: center;
	    }

	    .compact-list {
	      border: 1px solid var(--line);
	      border-radius: 8px;
	      padding: 10px;
	      background: #fff;
	      color: var(--muted);
	      font-size: 13px;
	      max-height: 160px;
	      overflow: auto;
	    }

	    .detail-section {
	      background: var(--panel);
	      border: 1px solid var(--line);
	      box-shadow: var(--shadow);
	      border-radius: 8px;
	      overflow: hidden;
	    }

	    .detail-section > summary {
	      cursor: pointer;
	      padding: 14px 16px;
	      font-weight: 720;
	      border-bottom: 1px solid var(--line);
	    }

	    .detail-body {
	      padding: 14px 16px 16px;
	      display: grid;
	      gap: 14px;
	    }

		    @media (max-width: 900px) {
		      main { grid-template-columns: 1fr; }
		      .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
		      .inline-form { grid-template-columns: 1fr; }
		      .week-details { grid-template-columns: 1fr; }
		      .side { grid-template-columns: 1fr; }
		      .topbar { align-items: flex-start; flex-direction: column; }
		      .toolbar { justify-content: flex-start; }
		      .table-wrap { max-height: none; }
    }
  </style>
</head>
<body>
  <header>
    <div class="topbar">
      <div>
        <h1>Corrector Local De Bitácoras</h1>
        <div class="path">BITACORAS CRUDAS → BITACORAS CORREGIDAS</div>
	      </div>
	      <div class="toolbar">
	        <button id="refreshBtn">Actualizar</button>
	      </div>
	    </div>
	  </header>

	  <main>
	    <div class="main-stack">
	      <section>
	        <div class="section-head">
	          <h2>Flujo Guiado</h2>
	          <span id="count" class="pill">0 crudos</span>
	        </div>
	        <div class="body">
	          <div id="workflowStatus" class="workflow-status"></div>
	          <div id="status" class="status"></div>
	          <div class="step-list">
	            <div id="stepSetup" class="step-card">
	              <div class="step-number">1</div>
	              <div class="step-content">
	                <div class="step-title">
	                  <h2>Coloca los archivos</h2>
	                  <span id="stepSetupPill" class="pill">pendiente</span>
	                </div>
	                <div id="setupSummary" class="step-summary"></div>
	                <div class="inline-form">
	                  <input id="serviceFileInput" type="text" placeholder="/ruta/al/archivo DT .xlsx">
	                  <button id="saveServiceFileBtn">Guardar DT</button>
	                </div>
	                <div id="coverageSource" class="path"></div>
	                <div id="foldersInfo" class="path"></div>
	                <div id="serviceFiles" class="service-files"></div>
	                <div class="action-row">
	                  <button id="coverageBtn" class="primary">Validar DT</button>
	                </div>
	              </div>
	            </div>

	            <div id="stepExtras" class="step-card">
	              <div class="step-number">2</div>
	              <div class="step-content">
	                <div class="step-title">
	                  <h2>Elimina crudos de más</h2>
	                  <span id="stepExtrasPill" class="pill">pendiente</span>
	                </div>
	                <div id="extrasSummary" class="step-summary"></div>
	                <div class="action-row">
	                  <button id="cleanExtrasBtn" class="danger">Eliminar crudos de más</button>
	                </div>
	              </div>
	            </div>

	            <div id="stepMissing" class="step-card">
	              <div class="step-number">3</div>
	              <div class="step-content">
	                <div class="step-title">
	                  <h2>Completa faltantes</h2>
	                  <span id="stepMissingPill" class="pill">pendiente</span>
	                </div>
	                <div id="missingSummary" class="step-summary"></div>
	                <div id="coverageSummary" class="summary-grid"></div>
	                <div id="workflowMissingList" class="compact-list"></div>
	              </div>
	            </div>

	            <div id="stepProcess" class="step-card">
	              <div class="step-number">4</div>
	              <div class="step-content">
	                <div class="step-title">
	                  <h2>Corrige bitácoras</h2>
	                  <span id="stepProcessPill" class="pill">pendiente</span>
	                </div>
	                <div id="processSummary" class="step-summary"></div>
	                <div class="action-row">
	                  <button id="scanTextsBtn">Buscar textos</button>
	                  <button id="saveTextDecisionsBtn">Guardar decisiones</button>
	                  <button id="allBtn" class="primary">Corregir crudos válidos</button>
	                </div>
	                <div id="reviewTexts" class="rules" style="margin-top: 10px;"></div>
	                <div id="emptyReview" class="empty" hidden>No hay textos desconocidos.</div>
	              </div>
	            </div>

	            <div id="stepFinalize" class="step-card">
	              <div class="step-number">5</div>
	              <div class="step-content">
	                <div class="step-title">
	                  <h2>Cierra la semana</h2>
	                  <span id="stepFinalizePill" class="pill">pendiente</span>
	                </div>
	                <div id="finalizeSummary" class="step-summary"></div>
	                <div class="week-form">
	                  <label class="field">
	                    <span>Desde</span>
	                    <input id="weekStartInput" type="date">
	                  </label>
	                  <label class="field">
	                    <span>Hasta</span>
	                    <input id="weekEndInput" type="date">
	                  </label>
	                  <label class="field">
	                    <span>Carpeta</span>
	                    <input id="weekFolderInput" type="text" placeholder="Semana 2026.06.01 al 2026.06.07">
	                  </label>
	                  <button id="weekPreviewBtn">Vista previa</button>
	                  <button id="weekFinalizeBtn" class="primary">Finalizar semana</button>
	                </div>
	                <div id="weekPreview" class="week-preview"></div>
	              </div>
	            </div>
	          </div>
	        </div>
	      </section>

	      <details class="detail-section">
	        <summary>Ver detalle técnico</summary>
	        <div class="detail-body">
	          <div class="section-head">
	            <h2>Crudos detectados</h2>
	            <div class="toolbar">
	              <button id="selectedBtn" class="primary">Procesar seleccionadas</button>
	            </div>
	          </div>
	          <div class="table-wrap">
	            <table>
	              <thead>
	                <tr>
	                  <th style="width:46px;"><input id="checkAll" type="checkbox" aria-label="Seleccionar todo"></th>
	                  <th>Archivo crudo</th>
	                  <th>Salida</th>
	                  <th>Semana</th>
	                  <th>Estado</th>
	                </tr>
	              </thead>
	              <tbody id="fileRows"></tbody>
	            </table>
	            <div id="emptyFiles" class="empty" hidden>No hay bitácoras .xlsx en la carpeta de crudas.</div>
	          </div>
	          <div>
	            <h2>Validación Completa</h2>
	            <div id="coverageWeeks"></div>
	            <div id="coverageDetails"></div>
	          </div>
	        </div>
	      </details>
	    </div>

    <div class="side">
      <section>
        <div class="section-head">
          <h2>Reemplazos</h2>
          <div class="toolbar">
            <button id="addRuleBtn">Agregar</button>
            <button id="saveRulesBtn" class="primary">Guardar</button>
          </div>
        </div>
        <div class="body">
          <div id="rules" class="rules"></div>
        </div>
      </section>

      <section>
        <div class="section-head">
          <h2>Historial</h2>
          <span id="historyCount" class="pill">0</span>
        </div>
        <div class="body">
          <div id="history" class="log"></div>
          <div id="emptyHistory" class="empty" hidden>Sin procesos todavía.</div>
        </div>
      </section>
    </div>
  </main>

  <script>
		    const state = { files: [], rules: null, history: [], unknownTexts: [], coverage: null, folders: null, serviceFiles: [], weekPreview: null, busy: false };
		    let didInitialScroll = false;

    const $ = (id) => document.getElementById(id);

    async function api(path, options = {}) {
      const response = await fetch(path, {
        headers: { "Content-Type": "application/json" },
        ...options,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Error local");
      return data;
    }

    function displayPath(value) {
      const parts = String(value || "").split(/[\\/]/).filter(Boolean);
      return parts.length ? parts[parts.length - 1] : "";
    }

	    function setBusy(busy) {
	      state.busy = busy;
	      const ids = [
	        "selectedBtn", "allBtn", "refreshBtn", "saveRulesBtn", "scanTextsBtn",
	        "saveTextDecisionsBtn", "coverageBtn", "cleanExtrasBtn", "saveServiceFileBtn",
	        "weekPreviewBtn", "weekFinalizeBtn",
	      ];
	      ids.forEach((id) => {
	        const element = $(id);
	        if (element) element.disabled = busy;
	      });
	      if (busy) {
	        $("status").textContent = "Procesando...";
	      } else {
	        renderWorkflow();
	      }
	    }

	    function renderFiles() {
	      $("count").textContent = `${state.files.length} archivo${state.files.length === 1 ? "" : "s"}`;
	      $("emptyFiles").hidden = state.files.length !== 0;
	      const firstProcessable = state.files.findIndex((file) => file.can_process !== false);
	      $("fileRows").innerHTML = state.files.map((file, index) => `
	        <tr>
	          <td><input class="file-check" type="checkbox" data-name="${escapeHtml(file.name)}" ${file.can_process === false ? "disabled" : ""} ${index === firstProcessable ? "checked" : ""}></td>
	          <td class="file-name">${escapeHtml(file.name)}</td>
	          <td class="output-name">${escapeHtml(file.output_name)}</td>
	          <td>${renderFileWeek(file)}</td>
	          <td>${renderFileStatus(file)}</td>
	        </tr>
	      `).join("");
	    }

	    function renderFileWeek(file) {
	      if (file.week_folder) return `<span class="pill ok">${escapeHtml(file.week_folder)}</span>`;
	      if (file.service_status === "de_mas") return '<span class="pill err">fuera del DT</span>';
	      if (file.service_status === "sin_dt") return '<span class="pill err">sin DT</span>';
	      return '<span class="pill warn">sin semana</span>';
	    }

	    function renderFileStatus(file) {
	      if (file.service_status === "de_mas") return '<span class="pill err">de más</span>';
	      if (file.service_status === "sin_dt") return '<span class="pill err">no procesar</span>';
	      return file.output_exists ? '<span class="pill warn">creará copia</span>' : '<span class="pill ok">nuevo</span>';
	    }

	    function renderReviewTexts() {
	      $("emptyReview").hidden = state.unknownTexts.length !== 0;
	      $("reviewTexts").innerHTML = state.unknownTexts.map((item) => `
        <div class="review-row">
          <div>
            <strong>${escapeHtml(item.text)}</strong>
            <div class="review-meta">${escapeHtml(item.files.join(", "))}</div>
            <div class="review-meta">${escapeHtml(item.cells.join(", "))}</div>
          </div>
          <div>
            <input type="text" class="review-target" data-source="${escapeAttr(item.text)}" value="${escapeAttr(item.text)}" placeholder="Texto corregido">
            <div class="review-meta">Déjalo igual para aceptarlo sin cambio.</div>
          </div>
        </div>
	      `).join("");
	    }

	    function renderFolders() {
	      const folders = state.folders || {};
	      $("foldersInfo").textContent = folders.dt_semanal
	        ? "DT SEMANAL: carpeta local detectada"
	        : "";
	      $("serviceFiles").innerHTML = state.serviceFiles.length
	        ? state.serviceFiles.map((file) => `
	          <div class="service-file">
	            <span>${escapeHtml(file.name)}</span>
	            <span class="pill ${file.active ? "ok" : "warn"}">${file.active ? "activo" : "guardado"}</span>
	          </div>
	        `).join("")
	        : '<div class="review-meta">Sin archivo DT en DT SEMANAL.</div>';
	    }

	    function renderCoverage() {
	      const coverage = state.coverage;
	      if (!coverage) {
	        $("coverageSource").textContent = "";
        $("coverageSummary").innerHTML = "";
        $("coverageWeeks").innerHTML = "";
        $("coverageDetails").innerHTML = "";
        return;
      }

      $("coverageSource").textContent = displayPath(coverage.source);
	      $("coverageSummary").innerHTML = `
	        <div class="metric"><strong>${coverage.expected_count}</strong><span>DT verdes</span></div>
	        <div class="metric"><strong>${coverage.found_count}</strong><span>Encontrados</span></div>
	        <div class="metric"><strong>${coverage.missing_count}</strong><span>Faltantes</span></div>
	        <div class="metric"><strong>${coverage.extra_raw_count || 0}</strong><span>Crudos de más</span></div>
	      `;
      $("coverageWeeks").innerHTML = `
        <table class="mini-table">
          <thead><tr><th>Semana</th><th>Esperados</th><th>Encontrados</th><th>Faltantes</th></tr></thead>
          <tbody>${coverage.by_week.map((week) => `
            <tr>
              <td>${escapeHtml(week.week_label)}</td>
              <td>${week.expected}</td>
              <td>${week.found}</td>
              <td>${week.missing}</td>
            </tr>
          `).join("")}</tbody>
        </table>
	      `;
	      const missing = coverage.missing.slice(0, 30).map((item) => `${item.dt} · ${item.destination}`).join("\n");
	      const extra = coverage.extra.slice(0, 30).map((item) => `${item.dt} · ${item.files.map(file => file.name).join(", ")}`).join("\n");
	      const extraRaw = (coverage.extra_raw || []).slice(0, 30).map((item) => `${item.dt || "sin DT"} · ${item.name}`).join("\n");
		      $("coverageDetails").innerHTML = `
		        <div class="log-item">
		          <strong>Faltantes</strong>
		          <div class="review-meta">${missing ? escapeHtml(missing).replaceAll("\n", "<br>") : "Sin faltantes."}</div>
	        </div>
	        <div class="log-item" style="margin-top: 10px;">
	          <strong>Crudos de más eliminables</strong>
	          <div class="review-meta">${extraRaw ? escapeHtml(extraRaw).replaceAll("\n", "<br>") : "Sin crudos de más."}</div>
	        </div>
	        <div class="log-item" style="margin-top: 10px;">
	          <strong>Otros de más detectados</strong>
	          <div class="review-meta">${extra ? escapeHtml(extra).replaceAll("\n", "<br>") : "Sin otros archivos de más."}</div>
		        </div>
			      `;
			    }

		    function renderWorkflow() {
		      const coverage = state.coverage || {};
		      const files = state.files || [];
		      const expected = Number(coverage.expected_count || 0);
		      const found = Number(coverage.found_count || 0);
		      const missing = Number(coverage.missing_count || 0);
		      const extraRaw = Number(coverage.extra_raw_count || 0);
		      const unknown = state.unknownTexts.length;
		      const hasDt = Boolean((state.serviceFiles || []).length || coverage.source);
		      const hasExpected = expected > 0;
		      const processable = files.filter((file) => file.can_process !== false);
		      const needsCorrection = processable.filter((file) => !file.output_exists).length;
		      const readyForChecks = hasExpected && extraRaw === 0;
		      const readyForProcess = readyForChecks && missing === 0 && unknown === 0 && needsCorrection > 0;
		      const readyToFinalize = readyForChecks && missing === 0 && unknown === 0 && needsCorrection === 0;

		      $("workflowStatus").textContent = workflowMessage({
		        hasDt, hasExpected, expected, found, missing, extraRaw, unknown, needsCorrection, readyToFinalize,
		      });

		      $("setupSummary").innerHTML = `
		        <div>DT semanal: ${hasDt ? "detectado" : "pendiente"}.</div>
		        <div>Carpeta de crudos: ${files.length} archivo${files.length === 1 ? "" : "s"}.</div>
		      `;
		      $("extrasSummary").textContent = hasExpected
		        ? extraRaw
		          ? `${extraRaw} crudo${extraRaw === 1 ? "" : "s"} no aparece${extraRaw === 1 ? "" : "n"} en los DT verdes. Elimínalo antes de corregir.`
		          : "No hay crudos de más. Puedes seguir."
		        : "Primero valida el archivo DT para saber si hay crudos de más.";
		      $("missingSummary").textContent = hasExpected
		        ? missing
		          ? `Faltan ${missing} DT verde${missing === 1 ? "" : "s"} por encontrar. Coloca esos crudos y vuelve a actualizar.`
		          : `Están completos los ${expected} DT verdes.`
		        : "Aún no hay DT verdes validados.";
		      $("processSummary").textContent = !hasExpected
		        ? "Primero valida DT y crudos."
		        : extraRaw
		          ? "Bloqueado hasta eliminar los crudos de más."
		          : missing
		            ? "Bloqueado hasta completar los crudos faltantes."
		            : unknown
		              ? `Hay ${unknown} texto${unknown === 1 ? "" : "s"} por revisar antes de corregir.`
		              : needsCorrection
		                ? `${needsCorrection} crudo${needsCorrection === 1 ? "" : "s"} válido${needsCorrection === 1 ? "" : "s"} listo${needsCorrection === 1 ? "" : "s"} para corregir.`
		                : "Todos los crudos válidos ya tienen salida corregida.";
		      $("finalizeSummary").textContent = readyToFinalize
		        ? "Listo para crear la carpeta semanal, mover corregidas, borrar crudos y eliminar el DT semanal."
		        : "Este paso se habilita cuando no hay extras, no faltan DT y ya están corregidas las bitácoras.";

		      const missingItems = (coverage.missing || []).slice(0, 24).map((item) => `${item.dt} · ${item.destination || ""}`);
		      $("workflowMissingList").innerHTML = missingItems.length
		        ? escapeHtml(missingItems.join("\n")).replaceAll("\n", "<br>")
		        : "Sin DT faltantes.";

		      markStep("stepSetup", "stepSetupPill", hasExpected ? "done" : "active", hasExpected ? "listo" : "actual");
		      markStep("stepExtras", "stepExtrasPill", !hasExpected ? "waiting" : extraRaw ? "blocked" : "done", !hasExpected ? "pendiente" : extraRaw ? "resolver" : "listo");
		      markStep("stepMissing", "stepMissingPill", !readyForChecks ? "waiting" : missing ? "blocked" : "done", !readyForChecks ? "pendiente" : missing ? "faltan" : "listo");
		      markStep("stepProcess", "stepProcessPill", !readyForChecks || missing ? "waiting" : unknown ? "blocked" : needsCorrection ? "active" : "done", !readyForChecks || missing ? "pendiente" : unknown ? "revisar" : needsCorrection ? "actual" : "listo");
		      markStep("stepFinalize", "stepFinalizePill", readyToFinalize ? "active" : "waiting", readyToFinalize ? "actual" : "pendiente");

		      if (!state.busy) {
		        $("refreshBtn").disabled = false;
		        $("saveServiceFileBtn").disabled = false;
		        $("coverageBtn").disabled = false;
		        $("cleanExtrasBtn").disabled = extraRaw === 0;
		        $("scanTextsBtn").disabled = !(readyForChecks && missing === 0);
		        $("saveTextDecisionsBtn").disabled = unknown === 0;
		        $("allBtn").disabled = !readyForProcess;
		        $("selectedBtn").disabled = !readyForProcess;
		        $("weekPreviewBtn").disabled = !(readyForChecks && missing === 0);
		        $("weekFinalizeBtn").disabled = !readyToFinalize;
		        $("checkAll").disabled = needsCorrection === 0;
		      }
		    }

		    function workflowMessage(info) {
		      if (!info.hasDt) return "Paso 1: coloca el archivo DT en DT SEMANAL y las bitácoras en BITACORAS CRUDAS.";
		      if (!info.hasExpected) return "Paso 1: valida el archivo DT para leer los renglones verdes.";
		      if (info.extraRaw) return `Paso 2: hay ${info.extraRaw} crudo${info.extraRaw === 1 ? "" : "s"} de más. Elimínalo${info.extraRaw === 1 ? "" : "s"} antes de seguir.`;
		      if (info.missing) return `Paso 3: faltan ${info.missing} DT verde${info.missing === 1 ? "" : "s"}. Descarga esos crudos y vuelve a actualizar.`;
		      if (info.unknown) return `Paso 4: hay ${info.unknown} texto${info.unknown === 1 ? "" : "s"} por decidir antes de corregir.`;
		      if (info.needsCorrection) return `Paso 4: todo está completo. Corrige ${info.needsCorrection} crudo${info.needsCorrection === 1 ? "" : "s"} válido${info.needsCorrection === 1 ? "" : "s"}.`;
		      if (info.readyToFinalize) return "Paso 5: ya puedes cerrar la semana y limpiar las carpetas.";
		      return "Listo para iniciar un nuevo ciclo.";
		    }

		    function markStep(stepId, pillId, stateName, label) {
		      const card = $(stepId);
		      const pill = $(pillId);
		      if (!card || !pill) return;
		      card.classList.remove("active", "done", "blocked");
		      pill.className = "pill";
		      if (stateName === "done") {
		        card.classList.add("done");
		        pill.classList.add("ok");
		      } else if (stateName === "active") {
		        card.classList.add("active");
		        pill.classList.add("ok");
		      } else if (stateName === "blocked") {
		        card.classList.add("blocked");
		        pill.classList.add("warn");
		      } else {
		        pill.classList.add("warn");
		      }
		      pill.textContent = label;
		    }

		    function renderWeekPreview() {
	      const preview = state.weekPreview;
	      if (!preview) {
	        $("weekPreview").innerHTML = "";
	        return;
	      }

	      const ready = preview.ready || [];
	      const rawOnly = preview.raw_only || [];
	      const missing = preview.missing || [];
	      const statusClass = preview.status === "ok" ? "ok" : preview.status === "blocked" || preview.status === "needs_review" ? "warn" : "err";
	      const statusText = preview.status ? preview.status : "vista previa";

	      $("weekPreview").innerHTML = `
	        <div class="summary-grid">
	          <div class="metric"><strong>${preview.expected_count || 0}</strong><span>DT verdes</span></div>
	          <div class="metric"><strong>${preview.corrected_count || ready.length}</strong><span>Corregidos</span></div>
	          <div class="metric"><strong>${preview.raw_only_count || rawOnly.length}</strong><span>Crudos</span></div>
	          <div class="metric"><strong>${preview.missing_count || missing.length}</strong><span>Faltantes</span></div>
	        </div>
	        <div class="log-item">
	          <div class="log-title">
	            <span>${escapeHtml(preview.folder_name || "")}</span>
	            <span class="pill ${statusClass}">${escapeHtml(statusText)}</span>
	          </div>
	          ${preview.error ? `<div style="color: var(--danger);">${escapeHtml(preview.error)}</div>` : ""}
	          ${preview.final_folder ? `<div class="review-meta">${escapeHtml(displayPath(preview.final_folder))}</div>` : ""}
	          ${preview.removed_dt_file ? `<div class="review-meta">DT eliminado: ${escapeHtml(preview.removed_dt_file.split("/").pop())}</div>` : ""}
	        </div>
	        <div class="week-details">
	          ${weekDetailBox("Listos", ready)}
	          ${weekDetailBox("Crudos", rawOnly)}
	          ${weekDetailBox("Faltantes", missing)}
	        </div>
	      `;
	    }

	    function weekDetailBox(title, items) {
	      const lines = items.slice(0, 24).map((item) => {
	        const destination = item.destination ? ` · ${item.destination}` : "";
	        return `${item.dt}${destination}`;
	      });
	      const more = items.length > 24 ? `<br>+ ${items.length - 24} más` : "";
	      return `
	        <div class="detail-box">
	          <strong>${escapeHtml(title)}</strong>
	          <div class="review-meta">${lines.length ? escapeHtml(lines.join("\n")).replaceAll("\n", "<br>") + more : "Sin registros."}</div>
	        </div>
	      `;
	    }

	    function renderRules() {
      const replacements = state.rules?.reemplazos || {};
      const entries = Object.entries(replacements);
      $("rules").innerHTML = entries.map(([source, target]) => ruleRow(source, target)).join("");
      if (!entries.length) addRuleRow();
    }

    function ruleRow(source = "", target = "") {
      return `
        <div class="rule-row">
          <input type="text" class="rule-source" value="${escapeAttr(source)}" placeholder="Texto original">
          <input type="text" class="rule-target" value="${escapeAttr(target)}" placeholder="Texto corregido">
          <button class="remove-rule" title="Quitar">×</button>
        </div>
      `;
    }

    function addRuleRow() {
      $("rules").insertAdjacentHTML("beforeend", ruleRow());
    }

    function collectRules() {
      const replacements = {};
      document.querySelectorAll(".rule-row").forEach((row) => {
        const source = row.querySelector(".rule-source").value.trim();
        const target = row.querySelector(".rule-target").value.trim();
        if (source) replacements[source] = target;
      });
      return { ...state.rules, reemplazos: replacements };
    }

    function renderHistory() {
      const history = [...state.history].reverse();
      $("historyCount").textContent = String(history.length);
      $("emptyHistory").hidden = history.length !== 0;
      $("history").innerHTML = history.map((item) => `
        <div class="log-item">
          <div class="log-title">
            <span>${escapeHtml(item.input)}</span>
            <span class="pill ${item.status === "ok" ? "ok" : item.status === "error" ? "err" : "warn"}">${escapeHtml(item.status)}</span>
          </div>
          <div>${escapeHtml(item.timestamp || "")}</div>
          ${item.output ? `<div>${escapeHtml(item.output.split("/").pop())}</div>` : ""}
          ${item.error ? `<div style="color: var(--danger);">${escapeHtml(item.error)}</div>` : ""}
          ${Array.isArray(item.changes) && item.changes.length ? `<ul>${item.changes.slice(0, 7).map(change => `<li>${escapeHtml(change)}</li>`).join("")}</ul>` : ""}
        </div>
      `).join("");
    }

	    async function loadAll() {
	      const [filesData, rulesData, historyData, reviewData, coverageData, foldersData] = await Promise.all([
	        api("/api/files"),
	        api("/api/rules"),
	        api("/api/history"),
	        api("/api/review-texts"),
	        api("/api/coverage"),
	        api("/api/folders"),
	      ]);
	      state.files = filesData.files;
	      state.rules = rulesData;
	      state.history = historyData.history;
	      state.unknownTexts = reviewData.unknown_texts;
	      state.coverage = coverageData;
	      state.folders = foldersData.folders;
	      state.serviceFiles = foldersData.service_files || [];
	      $("serviceFileInput").value = state.rules?.solicitudes?.archivo || "";
	      setDefaultWeekDates();
	      renderFiles();
	      renderRules();
	      renderHistory();
	      renderReviewTexts();
		      renderFolders();
		      renderCoverage();
		      renderWeekPreview();
		      renderWorkflow();
		      if (!didInitialScroll) {
		        window.scrollTo(0, 0);
		        didInitialScroll = true;
		      }
		    }

    async function processSelected(all = false) {
	      const files = all
	        ? []
	        : Array.from(document.querySelectorAll(".file-check:checked:not(:disabled)")).map((item) => item.dataset.name);
      if (!all && !files.length) {
        $("status").textContent = "Selecciona al menos una bitácora.";
        return;
      }
      setBusy(true);
      try {
        const data = await api("/api/process", {
          method: "POST",
          body: JSON.stringify(all ? { all: true } : { files }),
        });
        state.files = data.files;
        state.history = data.history;
        state.unknownTexts = data.unknown_texts || [];
        state.coverage = data.coverage || state.coverage;
        renderFiles();
        renderHistory();
        renderReviewTexts();
        renderCoverage();
        $("status").textContent = `${data.results.length} proceso${data.results.length === 1 ? "" : "s"} terminado${data.results.length === 1 ? "" : "s"}.`;
      } catch (error) {
        $("status").textContent = error.message;
      } finally {
        setBusy(false);
      }
    }

    async function scanTexts() {
      setBusy(true);
      try {
        const data = await api("/api/review-texts");
        state.unknownTexts = data.unknown_texts;
        renderReviewTexts();
        $("status").textContent = state.unknownTexts.length
          ? `${state.unknownTexts.length} texto${state.unknownTexts.length === 1 ? "" : "s"} por revisar.`
          : "No hay textos desconocidos.";
      } catch (error) {
        $("status").textContent = error.message;
      } finally {
        setBusy(false);
      }
    }

    async function saveTextDecisions() {
      const decisions = Array.from(document.querySelectorAll(".review-target")).map((input) => ({
        source: input.dataset.source,
        target: input.value.trim(),
      }));
      if (!decisions.length) {
        $("status").textContent = "No hay textos por guardar.";
        return;
      }
      setBusy(true);
      try {
        const data = await api("/api/text-decisions", {
          method: "POST",
          body: JSON.stringify({ decisions }),
        });
        state.rules = data.rules;
        state.unknownTexts = data.unknown_texts;
        renderRules();
        renderReviewTexts();
        $("status").textContent = "Decisiones guardadas en el diccionario.";
      } catch (error) {
        $("status").textContent = error.message;
      } finally {
        setBusy(false);
      }
    }

	    async function validateCoverage() {
	      setBusy(true);
	      try {
	        state.coverage = await api("/api/coverage", { method: "POST", body: JSON.stringify({}) });
	        renderCoverage();
        $("status").textContent = `Validación lista: ${state.coverage.found_count}/${state.coverage.expected_count} DT verdes encontrados.`;
      } catch (error) {
        $("status").textContent = error.message;
      } finally {
        setBusy(false);
	      }
	    }

	    async function cleanExtraRaw() {
	      const count = state.coverage?.extra_raw_count || 0;
	      if (!count) {
	        $("status").textContent = "No hay crudos de más para eliminar.";
	        return;
	      }
	      const confirmed = confirm(`Eliminar ${count} archivo${count === 1 ? "" : "s"} de BITACORAS CRUDAS?\n\nSolo se borrarán crudos cuyo DT no esté en los renglones verdes del archivo DT. No se corregirán ni se moverán.`);
	      if (!confirmed) return;

	      setBusy(true);
	      try {
	        const data = await api("/api/extra-raw", {
	          method: "POST",
	          body: JSON.stringify({}),
	        });
	        state.files = data.files || [];
	        state.coverage = data.coverage || state.coverage;
	        state.history = data.history || state.history;
	        renderFiles();
	        renderCoverage();
	        renderHistory();
	        $("status").textContent = `${data.result.deleted_count} crudo${data.result.deleted_count === 1 ? "" : "s"} de más eliminado${data.result.deleted_count === 1 ? "" : "s"}.`;
	      } catch (error) {
	        $("status").textContent = error.message;
	      } finally {
	        setBusy(false);
	      }
	    }

	    async function saveServiceFile() {
      const path = $("serviceFileInput").value.trim();
      if (!path) {
        $("status").textContent = "Escribe la ruta del archivo DT.";
        return;
      }
      setBusy(true);
      try {
        const data = await api("/api/service-file", {
          method: "POST",
          body: JSON.stringify({ path }),
        });
	        state.rules = data.rules;
	        state.files = data.files;
	        state.coverage = data.coverage;
	        state.folders = data.folders || state.folders;
	        state.serviceFiles = data.service_files || state.serviceFiles;
	        $("serviceFileInput").value = state.rules?.solicitudes?.archivo || "";
	        renderFiles();
	        renderRules();
	        renderFolders();
	        renderCoverage();
	        $("status").textContent = "Archivo DT guardado y validación actualizada.";
	      } catch (error) {
        $("status").textContent = error.message;
      } finally {
        setBusy(false);
	      }
	    }

	    function setDefaultWeekDates() {
	      if ($("weekStartInput").value || $("weekEndInput").value) return;
	      const today = new Date();
	      const mondayOffset = (today.getDay() + 6) % 7;
	      const start = new Date(today);
	      start.setDate(today.getDate() - mondayOffset);
	      const end = new Date(start);
	      end.setDate(start.getDate() + 6);
	      $("weekStartInput").value = formatDateInput(start);
	      $("weekEndInput").value = formatDateInput(end);
	      syncWeekFolderName();
	    }

	    function formatDateInput(date) {
	      const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
	      return local.toISOString().slice(0, 10);
	    }

	    function syncWeekFolderName() {
	      if ($("weekFolderInput").dataset.touched === "true") return;
	      const start = $("weekStartInput").value;
	      const end = $("weekEndInput").value;
	      if (!start || !end) return;
	      $("weekFolderInput").value = `Semana ${start.replaceAll("-", ".")} al ${end.replaceAll("-", ".")}`;
	    }

	    function weekPayload() {
	      const start = $("weekStartInput").value;
	      const end = $("weekEndInput").value;
	      if (!start || !end) throw new Error("Selecciona fecha inicial y fecha final.");
	      return {
	        start_date: start,
	        end_date: end,
	        folder_name: $("weekFolderInput").value.trim(),
	      };
	    }

	    async function previewWeek() {
	      setBusy(true);
	      try {
	        state.weekPreview = await api("/api/week-preview", {
	          method: "POST",
	          body: JSON.stringify(weekPayload()),
	        });
	        renderWeekPreview();
	        $("status").textContent = `Semana revisada: ${state.weekPreview.corrected_count}/${state.weekPreview.expected_count} DT corregidos.`;
	      } catch (error) {
	        $("status").textContent = error.message;
	      } finally {
	        setBusy(false);
	      }
	    }

	    async function finalizeWeek() {
	      let payload;
	      try {
	        payload = weekPayload();
	      } catch (error) {
	        $("status").textContent = error.message;
	        return;
	      }
	      const folder = payload.folder_name || `Semana ${payload.start_date.replaceAll("-", ".")} al ${payload.end_date.replaceAll("-", ".")}`;
	      const confirmed = confirm(`Finalizar ${folder}?\n\nSi todos los DT verdes están corregidos, se moverán a la carpeta semanal y se eliminarán los archivos de BITACORAS CRUDAS y DT SEMANAL.`);
	      if (!confirmed) return;

	      setBusy(true);
	      try {
	        const data = await api("/api/week-finalize", {
	          method: "POST",
	          body: JSON.stringify(payload),
	        });
	        state.weekPreview = data.result;
	        state.files = data.files || [];
	        state.coverage = data.coverage || state.coverage;
	        state.history = data.history || state.history;
	        state.serviceFiles = data.service_files || [];
	        renderFiles();
	        renderCoverage();
	        renderHistory();
	        renderFolders();
	        renderWeekPreview();
	        $("status").textContent = data.result.status === "ok"
	          ? "Semana finalizada y carpetas activas limpiadas."
	          : data.result.error || "La semana no pudo finalizarse.";
	      } catch (error) {
	        $("status").textContent = error.message;
	      } finally {
	        setBusy(false);
	      }
	    }

	    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#039;",
      }[char]));
    }

    function escapeAttr(value) {
      return escapeHtml(value).replace(/`/g, "&#096;");
    }

    $("refreshBtn").addEventListener("click", loadAll);
    $("selectedBtn").addEventListener("click", () => processSelected(false));
    $("allBtn").addEventListener("click", () => processSelected(true));
    $("addRuleBtn").addEventListener("click", addRuleRow);
	    $("scanTextsBtn").addEventListener("click", scanTexts);
		    $("saveTextDecisionsBtn").addEventListener("click", saveTextDecisions);
		    $("coverageBtn").addEventListener("click", validateCoverage);
		    $("cleanExtrasBtn").addEventListener("click", cleanExtraRaw);
		    $("saveServiceFileBtn").addEventListener("click", saveServiceFile);
	    $("weekPreviewBtn").addEventListener("click", previewWeek);
	    $("weekFinalizeBtn").addEventListener("click", finalizeWeek);
	    $("weekStartInput").addEventListener("change", syncWeekFolderName);
	    $("weekEndInput").addEventListener("change", syncWeekFolderName);
	    $("weekFolderInput").addEventListener("input", () => {
	      $("weekFolderInput").dataset.touched = "true";
	    });
	    $("checkAll").addEventListener("change", (event) => {
	      document.querySelectorAll(".file-check").forEach((item) => {
	        if (!item.disabled) item.checked = event.target.checked;
	      });
	    });
    $("rules").addEventListener("click", (event) => {
      if (event.target.classList.contains("remove-rule")) {
        event.target.closest(".rule-row").remove();
      }
    });
    $("saveRulesBtn").addEventListener("click", async () => {
      setBusy(true);
      try {
        state.rules = await api("/api/rules", {
          method: "POST",
          body: JSON.stringify(collectRules()),
        });
        renderRules();
        $("status").textContent = "Reglas guardadas.";
      } catch (error) {
        $("status").textContent = error.message;
      } finally {
        setBusy(false);
      }
    });

    loadAll().catch((error) => {
      $("status").textContent = error.message;
    });
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
