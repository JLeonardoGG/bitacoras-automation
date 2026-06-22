# Bitacoras Automation

Aplicacion local en Python para validar, corregir y organizar bitacoras operativas en Excel.

> **English summary:** Local Python application that validates, cleans and organizes operational Excel logs through a browser-based workflow.

![Vista principal](docs/screenshot.png)

## Problema que resuelve

El cierre semanal de bitacoras exigia revisar archivos uno por uno, detectar textos inconsistentes, corregir formulas y organizar entregables. La aplicacion concentra esas reglas en un flujo repetible y auditable.

## Funciones principales

- valida archivos contra una lista semanal de servicios;
- detecta textos no reconocidos antes de procesar;
- corrige formulas de kilometraje y reemplazos configurables;
- normaliza bordes, encabezados y anchos de columna;
- organiza salidas por semana y conserva un historial local;
- escucha solo en `127.0.0.1`.

## Arquitectura

```text
Navegador local
      |
      v
server.py (HTTP + API)
      |
      v
corrector.py (reglas y procesamiento)
      |
      v
Exceles locales / salidas corregidas
```

## Probar con datos ficticios

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python demo/create_demo.py
python server.py --port 18765 --open
```

La demo genera archivos totalmente ficticios dentro de las carpetas ignoradas por Git.

## Pruebas

```bash
python -m pytest
```

## Privacidad

El repositorio no contiene bitacoras reales. Exceles operativos, historial, reglas locales, logs y aplicaciones compiladas permanecen excluidos mediante `.gitignore`.

## Tecnologias

Python, `openpyxl`, servidor HTTP de la biblioteca estandar, HTML/CSS/JavaScript.

## Autor

[Jaime Leonardo Gonzalez Garcia](https://github.com/JLeonardoGG)

## Licencia

MIT
