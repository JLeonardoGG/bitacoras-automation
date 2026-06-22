from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
import unicodedata
import xml.etree.ElementTree as ET
from copy import copy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.styles import Border, PatternFill, Side
from openpyxl.utils import get_column_letter


BASE_DIR = Path(os.environ.get("BITACORAS_BASE_DIR", Path(__file__).resolve().parent)).resolve()
RAW_DIR = BASE_DIR / "BITACORAS CRUDAS"
OUTPUT_DIR = BASE_DIR / "BITACORAS CORREGIDAS"
RULES_PATH = BASE_DIR / "reglas_bitacora.json"


DEFAULT_RULES: dict[str, Any] = {
    "carpetas": {
        "crudas": "BITACORAS CRUDAS",
        "corregidas": "BITACORAS CORREGIDAS",
        "dt_semanal": "DT SEMANAL",
    },
    "reemplazos": {
        "EN COMPRA DE INSUMOS": "DETENCIÓN PARA ALIMENTOS",
        "DETENCIÓN AL SANITARIO": "DETENCIÓN PARA W.C.",
    },
    "columnas_ajustables": ["B", "C", "D", "E", "F", "G"],
    "anchos_columnas": {
        "B": {"min": 12, "max": 20, "padding": 3},
        "C": {"min": 18, "max": 60, "padding": 2},
        "D": {"min": 12, "max": 20, "padding": 2},
        "E": {"min": 18, "max": 42, "padding": 2},
        "F": {"min": 12, "max": 17, "padding": 1},
        "G": {"min": 7.66, "max": 9, "padding": 1},
    },
    "formato": {
        "hoja_preferida": "Formato",
        "fila_borde_puntos_intermedios": 25,
        "columnas_borde": "B:E",
        "columna_barra_gris": "D",
        "alto_encabezado": 16,
    },
    "revision_textos": {
        "pausar_si_desconocido": True,
        "columna_comentarios": "COMENTARIOS",
        "textos_conocidos": [
            "ESPERA DE TRANSPORTE",
            "INICIO DE RUTA",
            "EN RUTA",
            "DETENCIÓN PARA ALIMENTOS",
            "DETENCIÓN PARA W.C.",
            "ARRIBO A DESTINO Y LIBERACIÓN DE TRANSPORTE",
        ],
    },
    "solicitudes": {
        "archivo": "",
        "hoja": "Correos",
        "color_validar": "FF92D050",
        "columna_dt": "DT",
        "columna_fecha_semana": "Cita",
        "separar_por_semana": True,
    },
    "finalizacion": {
        "eliminar_crudas_al_finalizar": True,
        "eliminar_dt_al_finalizar": True,
    },
}


@dataclass
class ProcessResult:
    input: str
    output: str | None
    status: str
    changes: list[str]
    error: str | None = None
    unknown_texts: list[dict[str, Any]] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "input": self.input,
            "output": self.output,
            "status": self.status,
            "changes": self.changes,
            "error": self.error,
            "unknown_texts": self.unknown_texts or [],
        }


def load_rules(path: Path = RULES_PATH) -> dict[str, Any]:
    if not path.exists():
        return json.loads(json.dumps(DEFAULT_RULES, ensure_ascii=False))

    with path.open("r", encoding="utf-8") as handle:
        loaded = json.load(handle)

    return _merge_rules(loaded)


def save_rules(rules: dict[str, Any], path: Path = RULES_PATH) -> dict[str, Any]:
    merged = _merge_rules(rules)
    _validate_rules(merged)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(merged, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return merged


def raw_dir(rules: dict[str, Any] | None = None) -> Path:
    rules = rules or load_rules()
    return BASE_DIR / rules["carpetas"]["crudas"]


def output_dir(rules: dict[str, Any] | None = None) -> Path:
    rules = rules or load_rules()
    return BASE_DIR / rules["carpetas"]["corregidas"]


def dt_dir(rules: dict[str, Any] | None = None) -> Path:
    rules = rules or load_rules()
    return BASE_DIR / rules["carpetas"].get("dt_semanal", "DT SEMANAL")


def ensure_workspace_structure(rules: dict[str, Any] | None = None) -> dict[str, str]:
    rules = rules or load_rules()
    folders = {
        "crudas": raw_dir(rules),
        "corregidas": output_dir(rules),
        "dt_semanal": dt_dir(rules),
    }
    for folder in folders.values():
        folder.mkdir(parents=True, exist_ok=True)
    return {key: str(value) for key, value in folders.items()}


def list_service_files(rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    rules = rules or load_rules()
    folder = dt_dir(rules)
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for path in sorted(folder.glob("*.xlsx"), key=lambda item: item.stat().st_mtime, reverse=True):
        if path.name.startswith("~$"):
            continue
        files.append(
            {
                "name": path.name,
                "path": str(path),
                "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
                "active": path == _active_service_file(rules),
            }
        )
    return files


def list_input_files(rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    rules = rules or load_rules()
    ensure_workspace_structure(rules)
    source = raw_dir(rules)
    target = output_dir(rules)

    files: list[dict[str, Any]] = []
    service_index = load_service_index(rules)
    has_service_list = bool(service_index)
    for path in sorted(source.glob("*.xlsx"), key=lambda item: item.name.lower()):
        if path.name.startswith("~$"):
            continue

        output_name = build_output_filename(path.name)
        dt = extract_dt_from_filename(path.name)
        service = service_index.get(dt) if dt else None
        is_extra = has_service_list and (not dt or service is None)
        if not has_service_list:
            service_status = "sin_validacion_dt"
            can_process = True
        elif not dt:
            service_status = "sin_dt"
            can_process = False
        elif service is None:
            service_status = "de_mas"
            can_process = False
        else:
            service_status = "validado"
            can_process = True
        output_folder = target / service["week_folder"] if service else target
        output_path = output_folder / output_name
        files.append(
            {
                "name": path.name,
                "path": str(path),
                "dt": dt or "",
                "size": path.stat().st_size,
                "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
                "output_name": output_name,
                "week_folder": service["week_folder"] if service else "",
                "output_exists": output_path.exists(),
                "service_status": service_status,
                "can_process": can_process,
                "is_extra": is_extra,
            }
        )
    return files


def list_extra_raw_files(rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    rules = rules or load_rules()
    ensure_workspace_structure(rules)
    service_index = load_service_index(rules)
    if not service_index:
        return []

    extras = []
    for path in sorted(raw_dir(rules).glob("*.xlsx"), key=lambda item: item.name.lower()):
        if path.name.startswith("~$"):
            continue
        dt = extract_dt_from_filename(path.name)
        if dt and dt in service_index:
            continue
        extras.append(
            {
                "name": path.name,
                "path": str(path),
                "dt": dt or "",
                "reason": "No se encontró DT en el nombre." if not dt else "El DT no está en los renglones verdes.",
                "size": path.stat().st_size,
                "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
            }
        )
    return extras


def delete_extra_raw_files(rules: dict[str, Any] | None = None) -> dict[str, Any]:
    rules = rules or load_rules()
    source_dir = raw_dir(rules).resolve()
    deleted = []
    errors = []

    for item in list_extra_raw_files(rules):
        path = Path(item["path"])
        try:
            resolved = path.resolve()
            if resolved.parent != source_dir:
                raise ValueError("Archivo fuera de BITACORAS CRUDAS.")
            resolved.unlink()
            deleted.append(item)
        except Exception as exc:  # noqa: BLE001 - returned to local UI.
            errors.append({**item, "error": str(exc)})

    return {
        "status": "ok" if not errors else "partial",
        "deleted_count": len(deleted),
        "error_count": len(errors),
        "deleted": deleted,
        "errors": errors,
    }


def process_file(filename: str | Path, rules: dict[str, Any] | None = None) -> ProcessResult:
    rules = rules or load_rules()
    source_dir = raw_dir(rules)
    target_dir = output_dir(rules)
    target_dir.mkdir(parents=True, exist_ok=True)

    input_path = Path(filename)
    if not input_path.is_absolute():
        input_path = source_dir / input_path

    if input_path.name.startswith("~$") or input_path.suffix.lower() != ".xlsx":
        return ProcessResult(input_path.name, None, "skipped", [], "Solo se procesan archivos .xlsx válidos.")

    if not input_path.exists():
        return ProcessResult(input_path.name, None, "error", [], "No se encontró el archivo de entrada.")

    changes: list[str] = []
    output_name = build_output_filename(input_path.name)

    try:
        workbook = load_workbook(input_path, data_only=False)
        sheet = _select_sheet(workbook, rules)

        unknown_texts = find_unknown_texts_in_sheet(sheet, input_path.name, rules)
        if unknown_texts and rules.get("revision_textos", {}).get("pausar_si_desconocido", True):
            return ProcessResult(
                input_path.name,
                None,
                "needs_review",
                ["Se pausó: hay textos de seguimiento que no están en el diccionario."],
                "Corrige o acepta los textos desconocidos y vuelve a procesar.",
                unknown_texts,
            )

        target_dir = _target_dir_for_sheet(target_dir, sheet, input_path.name, rules, changes)
        target_dir.mkdir(parents=True, exist_ok=True)
        output_path = unique_output_path(target_dir / output_name)

        formula_cache = _correct_odometer_formulas(sheet, changes)
        _apply_text_replacements(sheet, rules, changes)
        _apply_table_borders_and_cleanup(sheet, rules, changes)
        _normalize_header_heights(sheet, rules, changes)
        _adjust_column_widths(sheet, rules, changes)

        workbook.calculation.fullCalcOnLoad = True
        workbook.calculation.forceFullCalc = True
        workbook.calculation.calcMode = "auto"
        workbook.save(output_path)
        if formula_cache:
            _write_formula_cache(output_path, {sheet.title: formula_cache})
            changes.append("Cache de fórmulas de kilometraje guardado para Windows.")

    except Exception as exc:  # noqa: BLE001 - returned to the local UI.
        return ProcessResult(input_path.name, None, "error", changes, str(exc))

    changes.append(f"Guardado como {output_path.name}")
    return ProcessResult(input_path.name, str(output_path), "ok", changes)


def process_many(filenames: list[str], rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    rules = rules or load_rules()
    return [process_file(name, rules).to_dict() for name in filenames]


def collect_unknown_texts(filenames: list[str] | None = None, rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    rules = rules or load_rules()
    source = raw_dir(rules)
    if filenames is None:
        paths = [Path(item["path"]) for item in list_input_files(rules)]
    else:
        paths = [Path(name) if Path(name).is_absolute() else source / str(name) for name in filenames]

    grouped: dict[str, dict[str, Any]] = {}
    for path in paths:
        if not path.exists() or path.name.startswith("~$") or path.suffix.lower() != ".xlsx":
            continue
        workbook = load_workbook(path, data_only=False)
        sheet = _select_sheet(workbook, rules)
        for item in find_unknown_texts_in_sheet(sheet, path.name, rules):
            key = item["normalized"]
            grouped.setdefault(key, {"text": item["text"], "normalized": key, "files": [], "cells": []})
            grouped[key]["files"].append(path.name)
            grouped[key]["cells"].extend(item["cells"])

    result = list(grouped.values())
    for item in result:
        item["files"] = sorted(set(item["files"]))
        item["cells"] = sorted(set(item["cells"]))
    return sorted(result, key=lambda item: item["text"])


def find_unknown_texts_in_sheet(sheet: Any, filename: str, rules: dict[str, Any]) -> list[dict[str, Any]]:
    review_rules = rules.get("revision_textos", {})
    comments_col = _find_tracking_comments_column(sheet, review_rules.get("columna_comentarios", "COMENTARIOS"))
    if not comments_col:
        return []

    header_row, col_index = comments_col
    known = _known_tracking_texts(rules)
    grouped: dict[str, dict[str, Any]] = {}

    for row_index in range(header_row + 1, sheet.max_row + 1):
        if not any(_cell_has_value(sheet.cell(row_index, col)) for col in range(2, 6)):
            break
        cell = sheet.cell(row_index, col_index)
        if not isinstance(cell.value, str) or not cell.value.strip():
            continue
        normalized = _normalize_text(cell.value)
        if normalized in known:
            continue
        grouped.setdefault(
            normalized,
            {"text": cell.value.strip(), "normalized": normalized, "files": [filename], "cells": []},
        )
        grouped[normalized]["cells"].append(cell.coordinate)

    return list(grouped.values())


def apply_text_review_decisions(decisions: list[dict[str, str]], rules: dict[str, Any] | None = None) -> dict[str, Any]:
    rules = rules or load_rules()
    replacements = dict(rules.get("reemplazos", {}))
    known_texts = list(rules.get("revision_textos", {}).get("textos_conocidos", []))
    known_norm = {_normalize_text(item) for item in known_texts}

    for decision in decisions:
        source = str(decision.get("source", "")).strip()
        target = str(decision.get("target", "")).strip()
        if not source:
            continue
        if target and _normalize_text(source) != _normalize_text(target):
            replacements[source] = target
            if _normalize_text(target) not in known_norm:
                known_texts.append(target)
                known_norm.add(_normalize_text(target))
        elif _normalize_text(source) not in known_norm:
            known_texts.append(source)
            known_norm.add(_normalize_text(source))

    rules["reemplazos"] = replacements
    rules.setdefault("revision_textos", {})["textos_conocidos"] = known_texts
    return save_rules(rules)


def load_service_rows(rules: dict[str, Any] | None = None, only_green: bool = True) -> list[dict[str, Any]]:
    rules = rules or load_rules()
    config = rules.get("solicitudes", {})
    path = _active_service_file(rules)
    if not path:
        return []
    if not path.exists():
        return []

    workbook = load_workbook(path, data_only=False)
    sheet_name = config.get("hoja")
    sheet = workbook[sheet_name] if sheet_name in workbook.sheetnames else workbook.active
    headers = _sheet_headers(sheet)
    dt_col = headers.get(_normalize_text(config.get("columna_dt", "DT")))
    date_col = headers.get(_normalize_text(config.get("columna_fecha_semana", "Cita")))
    destination_col = headers.get(_normalize_text("Destino"))
    number_col = headers.get(_normalize_text("No."))
    if not dt_col:
        return []

    green = str(config.get("color_validar", "FF92D050")).upper()
    rows: list[dict[str, Any]] = []
    for row_index in range(2, sheet.max_row + 1):
        is_green = _row_has_fill(sheet, row_index, green)
        if only_green and not is_green:
            continue
        dt = _dt_value(sheet.cell(row_index, dt_col).value)
        if not dt:
            continue
        date_value = sheet.cell(row_index, date_col).value if date_col else None
        week = _week_info(date_value if isinstance(date_value, datetime) else None)
        rows.append(
            {
                "dt": dt,
                "row": row_index,
                "number": sheet.cell(row_index, number_col).value if number_col else None,
                "destination": sheet.cell(row_index, destination_col).value if destination_col else "",
                "date": date_value.isoformat(timespec="minutes") if isinstance(date_value, datetime) else "",
                "week_label": week["label"],
                "week_folder": week["folder"],
                "is_green": is_green,
            }
        )
    return rows


def load_service_index(rules: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    return {row["dt"]: row for row in load_service_rows(rules, only_green=True)}


def analyze_service_coverage(rules: dict[str, Any] | None = None) -> dict[str, Any]:
    rules = rules or load_rules()
    expected_rows = load_service_rows(rules, only_green=True)
    expected = {row["dt"]: row for row in expected_rows}
    present = _scan_bitacora_files(rules)

    found = []
    missing = []
    extra = []
    for dt, row in expected.items():
        files = present.get(dt, [])
        if files:
            found.append({**row, "files": files})
        else:
            missing.append(row)

    for dt, files in sorted(present.items()):
        if dt not in expected:
            extra.append({"dt": dt, "files": files})

    by_week: dict[str, dict[str, Any]] = {}
    for row in expected_rows:
        key = row["week_folder"] or "SIN SEMANA"
        by_week.setdefault(key, {"week_folder": key, "week_label": row["week_label"], "expected": 0, "found": 0, "missing": 0})
        by_week[key]["expected"] += 1
        if row["dt"] in present:
            by_week[key]["found"] += 1
        else:
            by_week[key]["missing"] += 1

    extra_raw = list_extra_raw_files(rules)
    return {
        "source": str(_active_service_file(rules) or Path(rules.get("solicitudes", {}).get("archivo", ""))),
        "expected_count": len(expected_rows),
        "found_count": len(found),
        "missing_count": len(missing),
        "extra_count": len(extra),
        "extra_raw_count": len(extra_raw),
        "found": sorted(found, key=lambda item: item["dt"]),
        "missing": sorted(missing, key=lambda item: item["dt"]),
        "extra": extra,
        "extra_raw": extra_raw,
        "by_week": sorted(by_week.values(), key=lambda item: item["week_folder"]),
    }


def preview_week_finalization(
    start_date: str,
    end_date: str,
    folder_name: str | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rules = rules or load_rules()
    start, end = _parse_date_range(start_date, end_date)
    folder = _folder_name_for_range(start, end, folder_name)
    expected_rows = _service_rows_in_date_range(start, end, rules)
    raw_files = _scan_bitacora_paths(raw_dir(rules))
    corrected_files = _scan_bitacora_paths(output_dir(rules))

    ready = []
    raw_only = []
    missing = []
    for row in expected_rows:
        dt = row["dt"]
        corrected = corrected_files.get(dt, [])
        raw = raw_files.get(dt, [])
        item = {**row, "raw_files": raw, "corrected_files": corrected}
        if corrected:
            ready.append(item)
        elif raw:
            raw_only.append(item)
        else:
            missing.append(item)

    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "folder_name": folder,
        "expected_count": len(expected_rows),
        "corrected_count": len(ready),
        "raw_only_count": len(raw_only),
        "missing_count": len(missing),
        "ready": sorted(ready, key=lambda item: item["dt"]),
        "raw_only": sorted(raw_only, key=lambda item: item["dt"]),
        "missing": sorted(missing, key=lambda item: item["dt"]),
    }


def finalize_week(
    start_date: str,
    end_date: str,
    folder_name: str | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rules = rules or load_rules()
    preview = preview_week_finalization(start_date, end_date, folder_name, rules)
    if preview["expected_count"] == 0:
        return {**preview, "status": "error", "error": "No hay DT verdes en ese rango de fechas."}
    if preview["missing_count"]:
        return {**preview, "status": "blocked", "error": "Faltan DT verdes; no se finalizó la semana."}

    raw_files_to_process = []
    for item in preview["raw_only"]:
        raw_files_to_process.extend(file["path"] for file in item["raw_files"])

    unknowns = collect_unknown_texts(raw_files_to_process, rules) if raw_files_to_process else []
    if unknowns:
        return {
            **preview,
            "status": "needs_review",
            "error": "Hay textos desconocidos antes de finalizar.",
            "unknown_texts": unknowns,
        }

    process_results = []
    for raw_path in raw_files_to_process:
        result = process_file(Path(raw_path), rules).to_dict()
        process_results.append(result)
        if result["status"] != "ok":
            return {
                **preview,
                "status": result["status"],
                "error": result.get("error") or "No se pudo corregir un archivo crudo.",
                "process_results": process_results,
            }

    refreshed = preview_week_finalization(start_date, end_date, folder_name, rules)
    if refreshed["missing_count"] or refreshed["raw_only_count"]:
        return {
            **refreshed,
            "status": "blocked",
            "error": "Aún faltan DT corregidos después de procesar crudas.",
            "process_results": process_results,
        }

    final_dir = output_dir(rules) / refreshed["folder_name"]
    final_dir.mkdir(parents=True, exist_ok=True)

    corrected_files = _scan_bitacora_paths(output_dir(rules))
    raw_files = _scan_bitacora_paths(raw_dir(rules))
    expected_dts = {item["dt"] for item in refreshed["ready"]}

    moved_corrected = []
    removed_raw = []
    for dt in sorted(expected_dts):
        for file_info in corrected_files.get(dt, []):
            source = Path(file_info["path"])
            if not source.exists():
                continue
            if source.parent.resolve() == final_dir.resolve():
                moved_corrected.append({"dt": dt, "from": str(source), "to": str(source), "kept": True})
                continue
            target = unique_output_path(final_dir / source.name)
            shutil.move(str(source), str(target))
            moved_corrected.append({"dt": dt, "from": str(source), "to": str(target), "kept": False})

        for file_info in raw_files.get(dt, []):
            source = Path(file_info["path"])
            if not source.exists():
                continue
            if rules.get("finalizacion", {}).get("eliminar_crudas_al_finalizar", True):
                source.unlink()
                removed_raw.append({"dt": dt, "path": str(source), "deleted": True})
            else:
                target_dir = BASE_DIR / "BITACORAS CRUDAS PROCESADAS" / refreshed["folder_name"]
                target_dir.mkdir(parents=True, exist_ok=True)
                target = unique_output_path(target_dir / source.name)
                shutil.move(str(source), str(target))
                removed_raw.append({"dt": dt, "path": str(source), "to": str(target), "deleted": False})

    removed_dt = None
    active_dt_file = _active_service_file(rules)
    if (
        active_dt_file
        and active_dt_file.exists()
        and active_dt_file.parent.resolve() == dt_dir(rules).resolve()
        and rules.get("finalizacion", {}).get("eliminar_dt_al_finalizar", True)
    ):
        removed_dt = str(active_dt_file)
        active_dt_file.unlink()

    return {
        **refreshed,
        "status": "ok",
        "error": None,
        "final_folder": str(final_dir),
        "process_results": process_results,
        "moved_corrected": moved_corrected,
        "removed_raw": removed_raw,
        "removed_dt_file": removed_dt,
    }


def build_output_filename(input_name: str) -> str:
    stem = Path(input_name).stem
    clean_stem = unicodedata.normalize("NFC", stem)

    date_match = re.search(r"(?P<year>20\d{2})[_\-.](?P<month>\d{2})[_\-.](?P<day>\d{2})", clean_stem)
    patrol_match = re.search(r"PATRULLA[_\s-]*(?P<patrol>[A-Z0-9]+)", clean_stem, flags=re.IGNORECASE)
    folio_match = re.search(r"FOLIO[_\s-]*(?P<folio>\d+)", clean_stem, flags=re.IGNORECASE)

    operation = _extract_operation_name(clean_stem, date_match.start() if date_match else None)
    if date_match:
        date_text = f"{date_match.group('year')}.{date_match.group('month')}.{date_match.group('day')}"
    else:
        date_text = "SIN FECHA"

    patrol = patrol_match.group("patrol") if patrol_match else "SIN ECO"
    folio = folio_match.group("folio") if folio_match else "SIN FOLIO"

    output = f"Bitácora de custodia - Operación {operation} - {date_text} - PATRULLA {patrol} - FOLIO {folio}.xlsx"
    return unicodedata.normalize("NFC", _safe_filename(output))


def extract_dt_from_filename(filename: str) -> str | None:
    folio_match = re.search(r"FOLIO[_\s-]*(?P<folio>\d+)", unicodedata.normalize("NFC", filename), flags=re.IGNORECASE)
    if folio_match:
        return folio_match.group("folio")
    return None


def unique_output_path(path: Path) -> Path:
    if not path.exists():
        return path

    for index in range(2, 1000):
        candidate = path.with_name(f"{path.stem}_v{index}{path.suffix}")
        if not candidate.exists():
            return candidate

    raise RuntimeError(f"No se pudo encontrar un nombre disponible para {path.name}")


def _deep_merge(default: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = json.loads(json.dumps(default, ensure_ascii=False))
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _merge_rules(override: dict[str, Any]) -> dict[str, Any]:
    structural = {key: value for key, value in override.items() if key != "reemplazos"}
    merged = _deep_merge(DEFAULT_RULES, structural)
    if "reemplazos" in override:
        merged["reemplazos"] = override["reemplazos"]
    return merged


def _validate_rules(rules: dict[str, Any]) -> None:
    if not isinstance(rules.get("reemplazos"), dict):
        raise ValueError("La sección 'reemplazos' debe ser un diccionario.")
    for key, value in rules["reemplazos"].items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError("Todos los reemplazos deben tener texto de origen y texto de destino.")


def _active_service_file(rules: dict[str, Any]) -> Path | None:
    folder = dt_dir(rules)
    if folder.exists():
        candidates = [
            path
            for path in folder.glob("*.xlsx")
            if path.is_file() and not path.name.startswith("~$")
        ]
        if candidates:
            return max(candidates, key=lambda item: item.stat().st_mtime)

    configured = str(rules.get("solicitudes", {}).get("archivo", "")).strip()
    if configured:
        path = Path(configured)
        if path.exists():
            return path
    return None


def _target_dir_for_sheet(base_target: Path, sheet: Any, filename: str, rules: dict[str, Any], changes: list[str]) -> Path:
    if not rules.get("solicitudes", {}).get("separar_por_semana", True):
        return base_target

    dt = _extract_dt_from_sheet(sheet) or extract_dt_from_filename(filename)
    if not dt:
        changes.append("No se encontró DT/FOLIO para separar por semana.")
        return base_target

    service = load_service_index(rules).get(dt)
    if not service:
        changes.append(f"DT {dt} no está en los renglones verdes de la solicitud; se guarda sin carpeta semanal.")
        return base_target

    folder = service.get("week_folder") or "SIN SEMANA"
    changes.append(f"DT {dt} validado contra solicitud verde; carpeta {folder}.")
    return base_target / folder


def _extract_dt_from_sheet(sheet: Any) -> str | None:
    folio_label = _find_label(sheet, ["FOLIO"])
    if folio_label:
        return _dt_value(sheet.cell(folio_label.row, folio_label.column + 1).value)
    return None


def _known_tracking_texts(rules: dict[str, Any]) -> set[str]:
    review_rules = rules.get("revision_textos", {})
    known = {_normalize_text(item) for item in review_rules.get("textos_conocidos", [])}
    for source, target in rules.get("reemplazos", {}).items():
        known.add(_normalize_text(source))
        known.add(_normalize_text(target))
    return known


def _find_tracking_comments_column(sheet: Any, header_name: str) -> tuple[int, int] | None:
    seguimiento = _find_label(sheet, ["SEGUIMIENTO"])
    if not seguimiento:
        return None

    expected = _normalize_text(header_name)
    for row_index in range(seguimiento.row + 1, min(sheet.max_row, seguimiento.row + 4) + 1):
        for col_index in range(1, sheet.max_column + 1):
            value = sheet.cell(row_index, col_index).value
            if isinstance(value, str) and _normalize_text(value) == expected:
                return row_index, col_index
    return None


def _sheet_headers(sheet: Any) -> dict[str, int]:
    headers: dict[str, int] = {}
    for col_index in range(1, sheet.max_column + 1):
        value = sheet.cell(1, col_index).value
        if isinstance(value, str) and value.strip():
            headers[_normalize_text(value)] = col_index
    return headers


def _row_has_fill(sheet: Any, row_index: int, color: str) -> bool:
    color = color.upper()
    matches = 0
    checked = 0
    for col_index in range(1, sheet.max_column + 1):
        cell = sheet.cell(row_index, col_index)
        if cell.value is None and not cell.fill.fill_type:
            continue
        checked += 1
        if _cell_fill_rgb(cell) == color:
            matches += 1
    return matches >= 3 and matches >= max(1, checked // 2)


def _cell_fill_rgb(cell: Cell) -> str:
    color = cell.fill.fgColor
    if color and color.type == "rgb" and color.rgb:
        return str(color.rgb).upper()
    return ""


def _dt_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    text = re.sub(r"\D+", "", str(value))
    return text or None


def _week_info(value: datetime | None) -> dict[str, str]:
    if value is None:
        return {"label": "Sin fecha", "folder": "SIN SEMANA"}
    start = value.date() - timedelta(days=value.weekday())
    end = start + timedelta(days=6)
    return {
        "label": f"{start.strftime('%Y.%m.%d')} al {end.strftime('%Y.%m.%d')}",
        "folder": f"Semana {start.strftime('%Y.%m.%d')} al {end.strftime('%Y.%m.%d')}",
    }


def _parse_date_range(start_date: str, end_date: str) -> tuple[date, date]:
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("Las fechas deben tener formato AAAA-MM-DD.") from exc
    if end < start:
        raise ValueError("La fecha final no puede ser anterior a la inicial.")
    return start, end


def _folder_name_for_range(start: date, end: date, folder_name: str | None = None) -> str:
    clean = _safe_filename(str(folder_name or "").strip())
    if clean:
        return clean
    return f"Semana {start.strftime('%Y.%m.%d')} al {end.strftime('%Y.%m.%d')}"


def _service_rows_in_date_range(start: date, end: date, rules: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for row in load_service_rows(rules, only_green=True):
        if not row.get("date"):
            continue
        try:
            service_date = datetime.fromisoformat(row["date"]).date()
        except ValueError:
            continue
        if start <= service_date <= end:
            rows.append(row)
    return rows


def _scan_bitacora_paths(folder: Path) -> dict[str, list[dict[str, str]]]:
    found: dict[str, list[dict[str, str]]] = {}
    if not folder.exists():
        return found
    for path in sorted(folder.rglob("*.xlsx"), key=lambda item: item.name.lower()):
        if path.name.startswith("~$"):
            continue
        dt = extract_dt_from_filename(path.name)
        if not dt:
            try:
                workbook = load_workbook(path, read_only=True, data_only=True)
                sheet = workbook["Formato"] if "Formato" in workbook.sheetnames else workbook.active
                dt = _extract_dt_from_sheet(sheet)
                workbook.close()
            except Exception:
                dt = None
        if not dt:
            continue
        found.setdefault(dt, []).append({"name": path.name, "path": str(path), "folder": path.parent.name})
    return found


def _scan_bitacora_files(rules: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    folders = [raw_dir(rules), output_dir(rules)]
    found: dict[str, list[dict[str, str]]] = {}
    for folder in folders:
        for dt, files in _scan_bitacora_paths(folder).items():
            found.setdefault(dt, []).extend(files)
    return found


def _select_sheet(workbook: Any, rules: dict[str, Any]) -> Any:
    preferred = rules.get("formato", {}).get("hoja_preferida", "Formato")
    if preferred in workbook.sheetnames:
        return workbook[preferred]
    return workbook.active


def _correct_odometer_formulas(sheet: Any, changes: list[str]) -> dict[str, float | int]:
    initial_label = _find_label(sheet, ["ODOMETRO INICIAL", "ODÓMETRO INICIAL"])
    final_label = _find_label(sheet, ["ODOMETRO FINAL", "ODÓMETRO FINAL"])
    mileage_label = _find_label(sheet, ["KILOMETRAJE FINAL"])
    total_label = _find_label(sheet, ["KM TOTAL"])

    if not initial_label or not final_label:
        changes.append("No se encontraron las etiquetas de odómetro; se omitieron fórmulas.")
        return {}

    initial_value = sheet.cell(initial_label.row, initial_label.column + 1)
    final_value = sheet.cell(final_label.row, final_label.column + 1)
    formula = f"={final_value.coordinate}-{initial_value.coordinate}"
    cached_result = _odometer_difference(initial_value.value, final_value.value)
    cache: dict[str, float | int] = {}

    if mileage_label:
        cell = sheet.cell(mileage_label.row, mileage_label.column + 1)
        _set_formula(cell, formula, "KILOMETRAJE FINAL", changes)
        if cached_result is not None:
            cache[cell.coordinate] = cached_result
    else:
        changes.append("No se encontró la etiqueta KILOMETRAJE FINAL.")

    if total_label:
        cell = sheet.cell(total_label.row, total_label.column + 1)
        _set_formula(cell, formula, "KM TOTAL", changes)
        if cached_result is not None:
            cache[cell.coordinate] = cached_result
    else:
        changes.append("No se encontró la etiqueta KM TOTAL.")

    if cached_result is None:
        changes.append("No se pudo calcular cache de kilometraje porque el odómetro no es numérico.")
    return cache


def _set_formula(cell: Cell, formula: str, label: str, changes: list[str]) -> None:
    if cell.value != formula:
        old = cell.value
        cell.value = formula
        changes.append(f"{label}: {old!r} → {formula}")


def _odometer_difference(initial_value: Any, final_value: Any) -> float | int | None:
    initial = _numeric_value(initial_value)
    final = _numeric_value(final_value)
    if initial is None or final is None:
        return None
    value = final - initial
    return int(value) if float(value).is_integer() else value


def _numeric_value(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0))


def _write_formula_cache(path: Path, sheet_cache: dict[str, dict[str, float | int]]) -> None:
    workbook_rel_path = "xl/_rels/workbook.xml.rels"
    workbook_path = "xl/workbook.xml"
    spreadsheet_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office_rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    ET.register_namespace("", spreadsheet_ns)
    ET.register_namespace("r", office_rel_ns)

    with zipfile.ZipFile(path, "r") as source_zip:
        workbook_xml = source_zip.read(workbook_path)
        rels_xml = source_zip.read(workbook_rel_path)
        sheet_paths = _worksheet_paths_by_name(workbook_xml, rels_xml, office_rel_ns, package_rel_ns)
        patches = {
            sheet_paths[sheet_name]: cache
            for sheet_name, cache in sheet_cache.items()
            if sheet_name in sheet_paths and cache
        }
        if not patches:
            return

        temp_path = path.with_name(f".{path.stem}.cache-tmp{path.suffix}")
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as target_zip:
            for item in source_zip.infolist():
                data = source_zip.read(item.filename)
                if item.filename in patches:
                    data = _patch_worksheet_formula_cache(data, patches[item.filename], spreadsheet_ns)
                target_zip.writestr(item, data)

    temp_path.replace(path)


def _worksheet_paths_by_name(
    workbook_xml: bytes,
    rels_xml: bytes,
    office_rel_ns: str,
    package_rel_ns: str,
) -> dict[str, str]:
    workbook_root = ET.fromstring(workbook_xml)
    rels_root = ET.fromstring(rels_xml)
    ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rels = {
        rel.attrib["Id"]: rel.attrib["Target"]
        for rel in rels_root.findall(f"{{{package_rel_ns}}}Relationship")
        if "Id" in rel.attrib and "Target" in rel.attrib
    }

    paths = {}
    for sheet in workbook_root.findall("main:sheets/main:sheet", ns):
        name = sheet.attrib.get("name")
        rel_id = sheet.attrib.get(f"{{{office_rel_ns}}}id")
        target = rels.get(rel_id or "")
        if not name or not target:
            continue
        if target.startswith("/"):
            path = target.lstrip("/")
        elif target.startswith("xl/"):
            path = target
        else:
            path = f"xl/{target}"
        paths[name] = path
    return paths


def _patch_worksheet_formula_cache(
    worksheet_xml: bytes,
    cache: dict[str, float | int],
    spreadsheet_ns: str,
) -> bytes:
    root = ET.fromstring(worksheet_xml)
    ns = f"{{{spreadsheet_ns}}}"
    changed = False

    for cell in root.findall(f".//{ns}c"):
        coordinate = cell.attrib.get("r")
        if coordinate not in cache:
            continue
        formula = cell.find(f"{ns}f")
        if formula is None:
            continue
        for value_node in list(cell.findall(f"{ns}v")):
            cell.remove(value_node)
        value_node = ET.Element(f"{ns}v")
        value_node.text = _excel_number_text(cache[coordinate])
        formula_index = list(cell).index(formula)
        cell.insert(formula_index + 1, value_node)
        cell.attrib.pop("t", None)
        changed = True

    if not changed:
        return worksheet_xml
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _excel_number_text(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    return f"{value:.10f}".rstrip("0").rstrip(".")


def _apply_text_replacements(sheet: Any, rules: dict[str, Any], changes: list[str]) -> None:
    replacements = {
        _normalize_text(source): target
        for source, target in rules.get("reemplazos", {}).items()
        if str(source).strip()
    }
    count = 0

    for row in sheet.iter_rows():
        for cell in row:
            if not isinstance(cell.value, str):
                continue
            normalized = _normalize_text(cell.value)
            if normalized in replacements and cell.value != replacements[normalized]:
                old = cell.value
                cell.value = replacements[normalized]
                count += 1
                changes.append(f"{cell.coordinate}: {old!r} → {cell.value!r}")

    if count == 0:
        changes.append("No hubo reemplazos de texto.")


def _apply_table_borders_and_cleanup(sheet: Any, rules: dict[str, Any], changes: list[str]) -> None:
    format_rules = rules.get("formato", {})
    start_col, end_col = _parse_column_range(format_rules.get("columnas_borde", "B:E"))
    fixed_row = int(format_rules.get("fila_borde_puntos_intermedios", 25))

    _add_top_border(sheet, fixed_row, start_col, end_col)
    changes.append(f"Borde superior agregado en {get_column_letter(start_col)}{fixed_row}:{get_column_letter(end_col)}{fixed_row}")

    followup_border_row = _find_followup_border_row(sheet)
    if not followup_border_row:
        changes.append("No se encontró la tabla de seguimiento para agregar el borde final.")
        return

    _add_top_border(sheet, followup_border_row, start_col, end_col)
    changes.append(
        f"Borde superior agregado en {get_column_letter(start_col)}{followup_border_row}:"
        f"{get_column_letter(end_col)}{followup_border_row}"
    )

    gray_col = format_rules.get("columna_barra_gris", "D")
    gray_col_index = _column_index(gray_col)
    removed = 0
    no_fill = PatternFill(fill_type=None)
    for row_index in range(followup_border_row, sheet.max_row + 1):
        cell = sheet.cell(row_index, gray_col_index)
        if cell.fill and cell.fill.fill_type:
            cell.fill = no_fill
            removed += 1

    if removed:
        changes.append(f"Barra gris limpiada en {gray_col}{followup_border_row}:{gray_col}{sheet.max_row}")
    else:
        changes.append("No se encontró barra gris debajo de seguimiento.")


def _normalize_header_heights(sheet: Any, rules: dict[str, Any], changes: list[str]) -> None:
    height = rules.get("formato", {}).get("alto_encabezado")
    if not height:
        return

    labels = [
        "DATOS DEL SERVICIO",
        "DATOS DE LA TRIPULACIÓN",
        "DATOS DE LA TRIPULACION",
        "DATOS DEL VEHÍCULO DE CUSTODÍA",
        "DATOS DEL VEHICULO DE CUSTODIA",
        "DATOS DEL OPERADOR DEL TRANSPORTE",
        "DATOS DEL VEHÍCULO DE TRANSPORTE",
        "DATOS DEL VEHICULO DE TRANSPORTE",
        "PUNTOS INTERMEDIOS DE ENTREGA",
    ]
    rows = {cell.row for cell in (_find_all_labels(sheet, labels))}
    changed = 0
    for row_index in rows:
        if sheet.row_dimensions[row_index].height != height:
            sheet.row_dimensions[row_index].height = height
            changed += 1
    if changed:
        changes.append(f"Altura de {changed} encabezados normalizada a {height}.")


def _adjust_column_widths(sheet: Any, rules: dict[str, Any], changes: list[str]) -> None:
    columns = rules.get("columnas_ajustables", ["B", "C", "D", "E", "F", "G"])
    limits = rules.get("anchos_columnas", {})

    updated: list[str] = []
    for column_letter in columns:
        col_index = _column_index(column_letter)
        max_len = 0
        for row_index in range(1, sheet.max_row + 1):
            cell = sheet.cell(row_index, col_index)
            max_len = max(max_len, _display_length(cell.value))

        config = limits.get(column_letter, {})
        min_width = float(config.get("min", 8))
        max_width = float(config.get("max", 45))
        padding = float(config.get("padding", 2))
        width = max(min_width, min(max_width, max_len + padding))
        width = round(width, 2)

        old_width = sheet.column_dimensions[column_letter].width
        if old_width != width:
            sheet.column_dimensions[column_letter].width = width
            updated.append(f"{column_letter}={width}")

    if updated:
        changes.append("Columnas ajustadas: " + ", ".join(updated))


def _find_followup_border_row(sheet: Any) -> int | None:
    seguimiento = _find_label(sheet, ["SEGUIMIENTO"])
    if not seguimiento:
        return None

    header_row = seguimiento.row + 1
    last_data_row = None
    for row_index in range(header_row + 1, sheet.max_row + 1):
        has_values = any(_cell_has_value(sheet.cell(row_index, col_index)) for col_index in range(2, 6))
        if has_values:
            last_data_row = row_index
            continue
        if last_data_row:
            break

    return (last_data_row + 1) if last_data_row else None


def _add_top_border(sheet: Any, row_index: int, start_col: int, end_col: int) -> None:
    top = Side(style="thin")
    for col_index in range(start_col, end_col + 1):
        cell = sheet.cell(row_index, col_index)
        border = cell.border
        cell.border = Border(
            left=copy(border.left),
            right=copy(border.right),
            top=top,
            bottom=copy(border.bottom),
            diagonal=copy(border.diagonal),
            diagonal_direction=border.diagonal_direction,
            diagonalUp=border.diagonalUp,
            diagonalDown=border.diagonalDown,
            outline=border.outline,
            vertical=copy(border.vertical),
            horizontal=copy(border.horizontal),
        )


def _find_label(sheet: Any, labels: list[str]) -> Cell | None:
    matches = _find_all_labels(sheet, labels)
    return matches[0] if matches else None


def _find_all_labels(sheet: Any, labels: list[str]) -> list[Cell]:
    normalized_labels = {_normalize_text(label) for label in labels}
    matches: list[Cell] = []
    for row in sheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str) and _normalize_text(cell.value) in normalized_labels:
                matches.append(cell)
    return matches


def _cell_has_value(cell: Cell) -> bool:
    if cell.value is None:
        return False
    if isinstance(cell.value, str) and not cell.value.strip():
        return False
    return True


def _display_length(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, datetime):
        return len("00/00/0000 00:00")
    if isinstance(value, str) and value.startswith("="):
        return 5
    text = str(value)
    return max((len(part) for part in text.splitlines()), default=0)


def _normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"\s+", " ", text.strip())
    return text.upper()


def _extract_operation_name(stem: str, date_start: int | None) -> str:
    before_date = stem[:date_start] if date_start is not None else stem
    parts = [part.strip(" _-") for part in before_date.split(" - ") if part.strip(" _-")]
    ignored = {
        "BITACORA ELECTRONICA",
        "BITÁCORA ELECTRÓNICA",
        "SERVICIO DE CUSTODIA",
    }

    candidates: list[str] = []
    for part in parts:
        normalized = _normalize_text(part)
        if normalized in {_normalize_text(item) for item in ignored}:
            continue
        if normalized.startswith("OPERACION "):
            remainder = part.split(" ", 1)[1].strip()
            if remainder:
                candidates.append(remainder)
            continue
        if normalized.startswith("OPERACIÓN "):
            remainder = part.split(" ", 1)[1].strip()
            if remainder:
                candidates.append(remainder)
            continue
        candidates.append(part)

    operation = candidates[-1] if candidates else "SERVICIO"
    operation = re.sub(r"\s+", " ", operation).strip()
    return operation.upper()


def _safe_filename(filename: str) -> str:
    filename = re.sub(r"[/:*?\"<>|]", "-", filename)
    filename = re.sub(r"\s+", " ", filename).strip()
    return filename


def _parse_column_range(value: str) -> tuple[int, int]:
    if ":" not in value:
        index = _column_index(value)
        return index, index
    start, end = value.split(":", 1)
    return _column_index(start), _column_index(end)


def _column_index(column: str) -> int:
    column = str(column).strip().upper()
    total = 0
    for char in column:
        if not ("A" <= char <= "Z"):
            continue
        total = total * 26 + (ord(char) - ord("A") + 1)
    if total <= 0:
        raise ValueError(f"Columna inválida: {column!r}")
    return total
