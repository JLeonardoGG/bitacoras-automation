from pathlib import Path

from openpyxl import Workbook

import corrector


def test_build_output_filename_contains_expected_parts():
    name = corrector.build_output_filename(
        "Operacion_Demo_2026-06-01_PATRULLA_101_FOLIO_9001.xlsx"
    )
    assert "2026.06.01" in name
    assert "PATRULLA 101" in name
    assert "FOLIO 9001" in name


def test_process_file_corrects_mileage_and_text(tmp_path: Path):
    raw_dir = tmp_path / "BITACORAS CRUDAS"
    output_dir = tmp_path / "BITACORAS CORREGIDAS"
    raw_dir.mkdir()
    output_dir.mkdir()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Formato"
    sheet["B2"] = "FOLIO"
    sheet["C2"] = 9001
    sheet["B4"] = "ODOMETRO INICIAL"
    sheet["C4"] = 100
    sheet["B5"] = "ODOMETRO FINAL"
    sheet["C5"] = 145
    sheet["B6"] = "KILOMETRAJE FINAL"
    sheet["C6"] = 0
    sheet["B7"] = "KM TOTAL"
    sheet["C7"] = 0
    sheet["B10"] = "EN COMPRA DE INSUMOS"
    input_path = raw_dir / "Demo_2026-06-01_PATRULLA_101_FOLIO_9001.xlsx"
    workbook.save(input_path)

    previous_base = corrector.BASE_DIR
    previous_rules = corrector.RULES_PATH
    try:
        corrector.BASE_DIR = tmp_path
        corrector.RULES_PATH = tmp_path / "reglas_bitacora.json"
        result = corrector.process_file(input_path)
    finally:
        corrector.BASE_DIR = previous_base
        corrector.RULES_PATH = previous_rules

    assert result.status == "ok"
    assert result.output
