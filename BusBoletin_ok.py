import io
import os
import re
import time
import urllib.parse
import threading
import traceback
from datetime import datetime
import requests
from pypdf import PdfReader, PdfWriter
from fpdf import FPDF
import flet as ft

# Session persistente
SESSION = requests.Session()

from urllib3.exceptions import InsecureRequestWarning
requests.urllib3.disable_warnings(InsecureRequestWarning)

URL_BASE = "https://consultabpj.poderjudicialcdmx.gob.mx:2096/consultaboletinpjcdmx"
URL_FILTRAR = f"{URL_BASE}/filtrar"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9"
}


def _limpiar_texto_fpdf(texto: str, max_palabra: int = 85) -> str:
    """
    Convierte a latin-1 seguro y divide cadenas continuas sin espacios (ej. _____)
    para evitar errores de espacio horizontal en fpdf2.
    """
    limpio = texto.encode("latin-1", "replace").decode("latin-1")
    lineas_procesadas = []
    for linea in limpio.splitlines():
        partes = []
        for palabra in linea.split(" "):
            while len(palabra) > max_palabra:
                partes.append(palabra[:max_palabra])
                palabra = palabra[max_palabra:]
            partes.append(palabra)
        lineas_procesadas.append(" ".join(partes))
    return "\n".join(lineas_procesadas)


def guardar_pagina_coincidencia(pdf_bytes, num_pagina, fecha_publicacion, identificador_archivo):
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    writer.add_page(reader.pages[num_pagina - 1])

    # Limpiamos caracteres no válidos para nombres de archivo en Windows/Linux
    id_limpio = re.sub(r'[\\/*?:"<>|\s]+', '_', identificador_archivo).strip('_')
    fecha_limpia = fecha_publicacion.replace(".", "").replace(" ", "_")
    nombre_archivo = f"Coincidencia_{id_limpio}_Pag_{num_pagina}_{fecha_limpia}.pdf"

    ruta_absoluta = os.path.abspath(nombre_archivo)
    with open(ruta_absoluta, "wb") as archivo_salida:
        writer.write(archivo_salida)

    return ruta_absoluta


def exportar_resultados_pdf(criterios: list, parametros_filtro: str, resultados_boletines: list, ruta_destino: str):
    """
    Genera un reporte PDF con los criterios de búsqueda y los hallazgos por boletín usando fpdf2.
    """
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Encabezado del reporte
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(13, 71, 161)
    pdf.cell(0, 10, "Reporte de Búsqueda - Boletín Judicial CDMX", new_x="LMARGIN", new_y="NEXT", align="C")

    pdf.set_font("Helvetica", "I", 9)
    pdf.set_text_color(100, 100, 100)
    fecha_emision = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    meta_texto = _limpiar_texto_fpdf(f"Generado el: {fecha_emision} | {parametros_filtro}")
    pdf.cell(0, 6, meta_texto, new_x="LMARGIN", new_y="NEXT", align="C")
    pdf.ln(6)

    # --- SECCIÓN 1: CRITERIOS DE BÚSQUEDA ---
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(0, 0, 0)
    pdf.cell(0, 8, "1. Criterios de Búsqueda Evaluados", new_x="LMARGIN", new_y="NEXT")

    pdf.set_fill_color(220, 225, 230)
    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(15, 7, "#", border=1, fill=True, align="C")
    pdf.cell(55, 7, "Expediente", border=1, fill=True)
    pdf.cell(120, 7, "Nombre / Apellido", border=1, fill=True, new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 9)
    for idx, crit in enumerate(criterios, start=1):
        exp = _limpiar_texto_fpdf(crit.get("expediente") or "-")
        nom = _limpiar_texto_fpdf(crit.get("nombre") or "-")
        pdf.cell(15, 7, str(idx), border=1, align="C")
        pdf.cell(55, 7, exp[:30], border=1)
        pdf.cell(120, 7, nom[:65], border=1, new_x="LMARGIN", new_y="NEXT")

    pdf.ln(8)

    # --- SECCIÓN 2: RESULTADOS POR BOLETÍN ---
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 8, "2. Resultados Obtenidos por Boletín", new_x="LMARGIN", new_y="NEXT")

    for bol in resultados_boletines:
        tiene_hallazgos = len(bol["hallazgos"]) > 0
        if tiene_hallazgos:
            pdf.set_fill_color(232, 245, 233)
            pdf.set_text_color(27, 94, 32)
        else:
            pdf.set_fill_color(245, 245, 245)
            pdf.set_text_color(80, 80, 80)

        pdf.set_font("Helvetica", "B", 9.5)
        titulo_bol = _limpiar_texto_fpdf(
            f"{bol['consecutivo']}) Fecha de publicación: {bol['fecha']} | "
            f"Boletín No. {bol['numero']} | Páginas: {bol['paginas']} | "
            f"Coincidencias: {len(bol['hallazgos'])}"
        )
        pdf.cell(0, 8, titulo_bol, border=1, fill=True, new_x="LMARGIN", new_y="NEXT")

        pdf.set_text_color(0, 0, 0)
        if tiene_hallazgos:
            for h_idx, h in enumerate(bol["hallazgos"], start=1):
                pdf.set_font("Helvetica", "B", 8.5)
                pdf.set_text_color(21, 101, 192)
                subtitulo = _limpiar_texto_fpdf(
                    f"   Coincidencia #{h_idx} [{h['criterio']}] - Página {h['pagina']}"
                )
                pdf.cell(0, 6, subtitulo, new_x="LMARGIN", new_y="NEXT")

                pdf.set_font("Courier", "", 8)
                pdf.set_text_color(30, 30, 30)
                pdf.set_x(pdf.l_margin)
                texto_seguro = _limpiar_texto_fpdf(h["texto_encontrado"])
                pdf.multi_cell(pdf.epw, 4.5, texto_seguro, border="L")
                pdf.ln(2)
        else:
            pdf.set_font("Helvetica", "I", 8.5)
            pdf.set_text_color(110, 110, 110)
            pdf.cell(0, 6, "   Ninguno de los registros apareció en este boletín.", new_x="LMARGIN", new_y="NEXT")

        pdf.ln(2)

    pdf.output(ruta_destino)
    return os.path.abspath(ruta_destino)


def peticion_con_reintentos(metodo, url, max_intentos=4, **kwargs):
    for intento in range(1, max_intentos + 1):
        try:
            if metodo.lower() == 'get':
                response = SESSION.get(url, **kwargs)
            elif metodo.lower() == 'post':
                response = SESSION.post(url, **kwargs)

            if response.status_code >= 500:
                time.sleep(4 * intento)
                continue

            return response

        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            if intento == max_intentos:
                raise e
            time.sleep(4 * intento)

    raise RuntimeError("El servidor del Poder Judicial no responde (Error 522 persistente).")


def extraer_registros_desde_html(html: str, limite: int = None):
    filas = re.findall(r'<tr[^>]*>.*?</tr>', html, re.DOTALL | re.IGNORECASE)
    registros = []

    for fila in filas:
        match_fecha = re.search(r'\b\d{1,2}-[a-z]{3,4}\.-\d{4}\b', fila, re.IGNORECASE)
        match_pdf = re.search(r'href=["\']([^"\']+\.pdf.*?)["\']', fila, re.IGNORECASE)

        if match_fecha and match_pdf:
            fecha = match_fecha.group(0)
            url_relativa = match_pdf.group(1)
            url_pdf = urllib.parse.urljoin(URL_BASE, url_relativa)

            registros.append({"fecha": fecha, "url_pdf": url_pdf})

            if limite is not None and len(registros) == limite:
                break

    return registros


def obtener_primeros_n_registros(limite: int = 5):
    response = peticion_con_reintentos('get', URL_BASE, headers=HEADERS, verify=False, timeout=60)
    response.raise_for_status()
    return extraer_registros_desde_html(response.text, limite=limite)


def obtener_registros_por_rango(fecha_ini: str, fecha_fin: str, traer_todos: bool = True, limite: int = None):
    response_get = peticion_con_reintentos('get', URL_BASE, headers=HEADERS, verify=False, timeout=60)
    response_get.raise_for_status()
    html_inicial = response_get.text

    match = re.search(r'name=["\']_token["\'][^>]*value=["\']([^"\']+)["\']', html_inicial, re.IGNORECASE)
    if not match:
        match = re.search(r'value=["\']([^"\']+)["\'][^>]*name=["\']_token["\']', html_inicial, re.IGNORECASE)

    if not match:
        raise ValueError("No se pudo extraer el _token de seguridad de la página.")

    token = match.group(1)

    headers_form = HEADERS.copy()
    headers_form["X-CSRF-TOKEN"] = token
    headers_form["X-Requested-With"] = "XMLHttpRequest"
    headers_form["Referer"] = URL_BASE

    datos_payload = {
        "_token": token,
        "fechainicial": fecha_ini,
        "fechafinal": fecha_fin,
        "MyTable_length": "-1" if traer_todos else str(limite or 10)
    }

    response_post = peticion_con_reintentos('post', URL_FILTRAR, data=datos_payload, headers=headers_form, verify=False, timeout=60)
    response_post.raise_for_status()

    registros = []
    try:
        data_json = response_post.json()
        html_contenido = ""
        if isinstance(data_json, dict):
            for clave in ["data", "aaData", "html", "table"]:
                if clave in data_json:
                    val = data_json[clave]
                    if isinstance(val, list):
                        html_contenido += "".join([str(item) for item in val])
                    elif isinstance(val, str):
                        html_contenido += val
        if html_contenido:
            registros = extraer_registros_desde_html(html_contenido, limite=None if traer_todos else limite)
    except Exception:
        pass

    if not registros:
        html_resultado = response_post.text
        if html_resultado:
            registros = extraer_registros_desde_html(html_resultado, limite=None if traer_todos else limite)

    if not registros:
        raise ValueError(f"No se pudieron extraer registros para el rango {fecha_ini} al {fecha_fin}.")

    return registros


def procesar_pdf_multiples_criterios(url_pdf: str, criterios_busqueda: list, fecha_publicacion: str = ""):
    """
    Descarga el PDF UNA sola vez y busca todos los criterios configurados en la rejilla.
    Soporta:
      - Solo Expediente
      - Solo Nombre/Apellido
      - Expediente Y Nombre/Apellido simultáneamente
    """
    response = peticion_con_reintentos('get', url_pdf, headers=HEADERS, verify=False, timeout=45)
    response.raise_for_status()
    pdf_bytes = response.content

    reader = PdfReader(io.BytesIO(pdf_bytes))
    paginas = len(reader.pages)
    resultados = []
    numero_boletin = None
    patron_num_boletin = re.compile(r"BOLET[IÍ]N\s+JUDICIAL\s+No\.?\s*(\d+)", re.IGNORECASE)

    # Precompilar expresiones regulares por cada criterio de la rejilla
    criterios_compilados = []
    for crit in criterios_busqueda:
        exp = crit["expediente"].strip()
        nom = crit["nombre"].strip()
        etiqueta = f"{exp} - {nom}".strip(" -")
        criterios_compilados.append({
            "etiqueta": etiqueta,
            "pat_exp": re.compile(rf"\b{re.escape(exp)}\b", re.IGNORECASE) if exp else None,
            "pat_nom": re.compile(rf"{re.escape(nom)}", re.IGNORECASE) if nom else None,
        })

    for num_pag, pagina in enumerate(reader.pages, start=1):
        texto = pagina.extract_text()
        if not texto:
            continue

        # Obtener el número de boletín desde el encabezado (ej. BOLETIN JUDICIAL No. 145)
        if numero_boletin is None:
            match_bol = patron_num_boletin.search(texto)
            if match_bol:
                numero_boletin = match_bol.group(1)

        lineas = texto.split('\n')
        for i, linea in enumerate(lineas):
            previo = lineas[i - 1] if i > 0 else ""
            siguiente = lineas[i + 1] if i < len(lineas) - 1 else ""
            bloque_texto = f"{previo}\n{linea}\n{siguiente}".strip()

            for crit in criterios_compilados:
                pat_exp = crit["pat_exp"]
                pat_nom = crit["pat_nom"]
                coincide = False

                if pat_exp and pat_nom:
                    # Si ambos existen: el expediente debe estar en la línea actual y el nombre en el bloque contextual
                    if pat_exp.search(linea) and pat_nom.search(bloque_texto):
                        coincide = True
                elif pat_exp:
                    # Solo expediente
                    if pat_exp.search(linea):
                        coincide = True
                elif pat_nom:
                    # Solo nombre
                    if pat_nom.search(linea):
                        coincide = True

                if coincide:
                    ruta_pdf = guardar_pagina_coincidencia(
                        pdf_bytes, num_pag, fecha_publicacion, crit["etiqueta"]
                    )
                    resultados.append({
                        "criterio": crit["etiqueta"],
                        "pagina": num_pag,
                        "texto_encontrado": bloque_texto,
                        "ruta_pdf": ruta_pdf
                    })

    return paginas, resultados, (numero_boletin or "S/N")


# --- INTERFAZ GRÁFICA CON FLET ---
def main(page: ft.Page):
    page.title = "Buscador de Expedientes - Boletín Judicial CDMX"
    page.window.width = 960
    page.window.height = 900
    page.padding = 15
    page.scroll = None
    
    def mostrar_mensaje(texto, bgcolor=None):
        if isinstance(texto, ft.SnackBar):
            bgcolor = bgcolor or texto.bgcolor
            texto = texto.content.value if isinstance(texto.content, ft.Text) else str(texto.content)

        txt_notificacion.value = str(texto)
        banner_notificacion.bgcolor = bgcolor or ft.Colors.BLUE_GREY_800
        banner_notificacion.visible = True
        page.update()

        def ocultar():
            time.sleep(4)
            banner_notificacion.visible = False
            page.run_thread(page.update)

        threading.Thread(target=ocultar, daemon=True).start()

    # Lista en memoria que respalda la rejilla de criterios
    criterios_lista = []

    # Almacena los datos de la última búsqueda finalizada para exportar a PDF
    ultimo_reporte = {
        "criterios": [],
        "parametros": "",
        "boletines": []
    }

    # Servicio FilePicker (Flet 1.0+: NO va en page.overlay)
    save_pdf_dialog = ft.FilePicker()
    page.services.append(save_pdf_dialog)

    def solicitar_exportar_pdf(e):
        import tkinter as tk
        from tkinter import filedialog

        fecha_tag = datetime.now().strftime("%Y%m%d_%H%M")

        # Abrir el explorador nativo de Windows en primer plano
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        ruta_seleccionada = filedialog.asksaveasfilename(
            parent=root,
            title="Guardar Reporte de Búsqueda en PDF",
            defaultextension=".pdf",
            initialfile=f"Reporte_Boletin_CDMX_{fecha_tag}.pdf",
            filetypes=[("Documentos PDF", "*.pdf"), ("Todos los archivos", "*.*")]
        )
        root.destroy()

        if not ruta_seleccionada:
            return

        ruta = ruta_seleccionada if ruta_seleccionada.lower().endswith(".pdf") else f"{ruta_seleccionada}.pdf"
        try:
            ruta_final = exportar_resultados_pdf(
                ultimo_reporte["criterios"],
                ultimo_reporte["parametros"],
                ultimo_reporte["boletines"],
                ruta
            )
            mostrar_mensaje(
                f"PDF exportado correctamente en: {ruta_final}",
                bgcolor=ft.Colors.GREEN_800
            )
        except Exception as ex:
            traceback.print_exc()
            mostrar_mensaje(
                f"Error al exportar PDF: {ex}",
                bgcolor=ft.Colors.RED_700
     )

    # Controles de captura rápida hacia la rejilla
    txt_expediente = ft.TextField(
        label="Expediente (Opcional si hay nombre)",
        hint_text="Ej: 2170/2024",
        width=260,
        autofocus=True
    )
    txt_nombre = ft.TextField(
        label="Nombre / Apellidos (Opcional si hay exp.)",
        hint_text="Ej: Montoya",
        width=320
    )

    tabla_criterios = ft.DataTable(
        columns=[
            ft.DataColumn(ft.Text("#", weight=ft.FontWeight.BOLD)),
            ft.DataColumn(ft.Text("Expediente", weight=ft.FontWeight.BOLD)),
            ft.DataColumn(ft.Text("Nombre / Apellido", weight=ft.FontWeight.BOLD)),
            ft.DataColumn(ft.Text("Acción", weight=ft.FontWeight.BOLD)),
        ],
        rows=[],
        heading_row_height=36,
        heading_row_color=ft.Colors.GREY_300,
        data_row_min_height=38,
        data_row_max_height=42,
        column_spacing=30,
    )

    def refrescar_tabla():
        tabla_criterios.rows.clear()
        for idx, item in enumerate(criterios_lista):
            tabla_criterios.rows.append(
                ft.DataRow(
                    cells=[
                        ft.DataCell(ft.Text(str(idx + 1))),
                        ft.DataCell(ft.Text(item["expediente"] or "—", weight=ft.FontWeight.W_500)),
                        ft.DataCell(ft.Text(item["nombre"] or "—")),
                        ft.DataCell(
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_color=ft.Colors.RED_600,
                                tooltip="Eliminar registro",
                                on_click=lambda e, i=idx: eliminar_criterio(i)
                            )
                        )
                    ]
                )
            )
        page.update()

    def agregar_criterio(e=None):
        exp = txt_expediente.value.strip()
        nom = txt_nombre.value.strip()

        if not exp and not nom:
            mostrar_mensaje(
                ft.SnackBar(
                    ft.Text("Captura al menos un Expediente, un Nombre o ambos para agregar a la rejilla."),
                    bgcolor=ft.Colors.ORANGE_800
                )
            )
            return

        # Evitar duplicados exactos
        for item in criterios_lista:
            if item["expediente"].lower() == exp.lower() and item["nombre"].lower() == nom.lower():
                mostrar_mensaje(ft.SnackBar(ft.Text("Este registro ya se encuentra en la rejilla.")))
                return

        criterios_lista.append({"expediente": exp, "nombre": nom})
        txt_expediente.value = ""
        txt_nombre.value = ""
        refrescar_tabla()
        page.run_task(txt_expediente.focus)

    def eliminar_criterio(indice: int):
        if 0 <= indice < len(criterios_lista):
            criterios_lista.pop(indice)
            refrescar_tabla()

    # Permitir agregar presionando Enter en cualquiera de los dos campos
    txt_expediente.on_submit = agregar_criterio
    txt_nombre.on_submit = agregar_criterio

    btn_agregar = ft.FilledButton(
        "Agregar a Búsqueda",
        icon=ft.Icons.ADD,
        on_click=agregar_criterio,
        height=48,
        bgcolor=ft.Colors.GREEN_900,
        color=ft.Colors.WHITE
    )
    contenedor_rejilla = ft.Container(
        content=ft.Column([tabla_criterios], scroll=ft.ScrollMode.AUTO),
        height=240,
        width=780,
        bgcolor=ft.Colors.GREY_200,
        border=ft.Border.all(1, ft.Colors.GREY_400),
        border_radius=8,
        padding=5
    )

    # Filtros de fecha y límite
    chk_fechas = ft.Checkbox(label="Filtrar por rango de fechas", value=False)
    txt_limite = ft.TextField(
        label="Boletines a consultar",
        value="5",
        width=200,
        text_align=ft.TextAlign.CENTER
    )

    txt_fecha_ini = ft.TextField(
        label="Fecha Inicial",
        hint_text="YYYY-MM-DD",
        value="2026-08-01",
        width=200,
        disabled=True
    )
    txt_fecha_fin = ft.TextField(
        label="Fecha Final",
        hint_text="YYYY-MM-DD",
        value="2026-09-15",
        width=200,
        disabled=True
    )

    date_picker_ini = ft.DatePicker(
        on_change=lambda e: setattr(txt_fecha_ini, "value", e.control.value.strftime("%Y-%m-%d")) or page.update()
    )
    date_picker_fin = ft.DatePicker(
        on_change=lambda e: setattr(txt_fecha_fin, "value", e.control.value.strftime("%Y-%m-%d")) or page.update()
    )

    page.overlay.extend([date_picker_ini, date_picker_fin])

    btn_cal_ini = ft.IconButton(
        icon=ft.Icons.CALENDAR_MONTH,
        tooltip="Seleccionar Fecha Inicial",
        disabled=True,
        on_click=lambda e: setattr(date_picker_ini, "open", True) or page.update()
    )
    btn_cal_fin = ft.IconButton(
        icon=ft.Icons.CALENDAR_MONTH,
        tooltip="Seleccionar Fecha Final",
        disabled=True,
        on_click=lambda e: setattr(date_picker_fin, "open", True) or page.update()
    )

    def toggle_fechas(e):
        habilitado = chk_fechas.value
        txt_fecha_ini.disabled = not habilitado
        txt_fecha_fin.disabled = not habilitado
        btn_cal_ini.disabled = not habilitado
        btn_cal_fin.disabled = not habilitado
        txt_limite.disabled = habilitado
        page.update()

    chk_fechas.on_change = toggle_fechas

    # Indicadores de Progreso y Estado
    pb_progreso = ft.ProgressBar(width=800, visible=False, value=0)
    lbl_estado = ft.Text("", italic=True, color=ft.Colors.BLUE_700, weight=ft.FontWeight.W_500, size=13)
    txt_notificacion = ft.Text("", color=ft.Colors.WHITE, weight=ft.FontWeight.W_500, size=13)
    banner_notificacion = ft.Container(
        content=ft.Row([
            ft.Icon(ft.Icons.INFO_OUTLINE, color=ft.Colors.WHITE, size=18),
            txt_notificacion
        ], alignment=ft.MainAxisAlignment.CENTER, spacing=8),
        padding=ft.Padding.symmetric(horizontal=16, vertical=10),
        border_radius=8,
        bgcolor=ft.Colors.GREEN_800,
        visible=False
    )

    # Contenedor de resultados
    lista_resultados_columna = ft.Column(scroll=ft.ScrollMode.AUTO, expand=True)
    resultados_container = ft.Container(
        content=lista_resultados_columna,
        expand=True,
        padding=15,
        bgcolor=ft.Colors.SURFACE,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=12
    )

    def actualizar_ui(fn):
        page.run_thread(fn)

    def bloquear_interfaz(bloquear: bool):
        txt_expediente.disabled = bloquear
        txt_nombre.disabled = bloquear
        btn_agregar.disabled = bloquear
        chk_fechas.disabled = bloquear
        txt_limite.disabled = bloquear if not chk_fechas.value else True
        btn_buscar.disabled = bloquear
        btn_limpiar.disabled = bloquear
        if chk_fechas.value:
            txt_fecha_ini.disabled = bloquear
            txt_fecha_fin.disabled = bloquear
            btn_cal_ini.disabled = bloquear
            btn_cal_fin.disabled = bloquear

        # Deshabilitar botones de eliminar de la rejilla mientras busca
        for row in tabla_criterios.rows:
            row.cells[3].content.disabled = bloquear

    def limpiar_campos(e=None):
        txt_expediente.value = ""
        txt_nombre.value = ""
        criterios_lista.clear()
        refrescar_tabla()

        ultimo_reporte["criterios"] = []
        ultimo_reporte["parametros"] = ""
        ultimo_reporte["boletines"] = []
        btn_exportar_pdf.visible = False
        banner_notificacion.visible = False

        chk_fechas.value = False
        txt_limite.value = "5"
        txt_limite.disabled = False
        txt_fecha_ini.value = "2026-08-01"
        txt_fecha_ini.disabled = True
        txt_fecha_fin.value = "2026-09-15"
        txt_fecha_fin.disabled = True
        btn_cal_ini.disabled = True
        btn_cal_fin.disabled = True

        lbl_estado.value = ""
        pb_progreso.visible = False
        pb_progreso.value = 0
        lista_resultados_columna.controls.clear()

        page.update()
        page.run_task(txt_expediente.focus)

    def tarea_busqueda_hilo(criterios_a_buscar: list):
        usar_rango = chk_fechas.value
        f_ini = txt_fecha_ini.value.strip() if usar_rango else None
        f_fin = txt_fecha_fin.value.strip() if usar_rango else None
        limite = int(txt_limite.value) if txt_limite.value.isdigit() else 5

        resultados_acumulados = []
        desc_filtro = f"Rango: {f_ini} al {f_fin}" if (f_ini and f_fin) else f"Últimos {limite} boletines"

        try:
            if f_ini and f_fin:
                def msg_ini():
                    lbl_estado.value = f"Consultando catálogo por rango ({f_ini} al {f_fin})..."
                    page.update()
                actualizar_ui(msg_ini)
                registros = obtener_registros_por_rango(f_ini, f_fin, traer_todos=True)
            else:
                def msg_ini_lim():
                    lbl_estado.value = f"Obteniendo los primeros {limite} registros..."
                    page.update()
                actualizar_ui(msg_ini_lim)
                registros = obtener_primeros_n_registros(limite)

            total = len(registros)

            for idx, reg in enumerate(registros, start=1):
                porcentaje = (idx - 1) / total

                def progreso_step(i=idx, p=porcentaje, f=reg['fecha']):
                    pb_progreso.value = p
                    lbl_estado.value = f"Analizando boletín {i} de {total} ({f}) para {len(criterios_a_buscar)} registro(s)... [{int(p * 100)}%]"
                    page.update()
                actualizar_ui(progreso_step)

                paginas, hallazgos, num_boletin = procesar_pdf_multiples_criterios(
                    reg["url_pdf"], criterios_a_buscar, reg["fecha"]
                )

                resultados_acumulados.append({
                    "consecutivo": idx,
                    "numero": num_boletin,
                    "fecha": reg["fecha"],
                    "paginas": paginas,
                    "hallazgos": hallazgos
                })

                header_text = f"{idx}) Fecha de publicación: {reg['fecha']} [ Boletín No. {num_boletin} ] (Total páginas: {paginas})"

                if hallazgos:
                    coincidencias_controls = []
                    for h_idx, item in enumerate(hallazgos, start=1):
                        ruta_url = f"file:///{item['ruta_pdf'].replace(os.sep, '/')}"

                        coincidencias_controls.append(
                            ft.Container(
                                content=ft.Column([
                                    ft.Row([
                                        ft.Text(
                                            f"Coincidencia #{h_idx} [{item['criterio']}] — Página {item['pagina']}",
                                            weight=ft.FontWeight.BOLD,
                                            color=ft.Colors.GREEN_700
                                        ),
                                        ft.TextButton(
                                            content=ft.Text("📄 Mostrar esta página"),
                                            url=ruta_url
                                        )
                                    ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                                    ft.Text(item["texto_encontrado"], font_family="Consolas", size=12)
                                ]),
                                padding=10,
                                bgcolor=ft.Colors.GREY_100,
                                border_radius=8
                            )
                        )

                    def agregar_resultado_exito(h_text=header_text, c_ctrls=coincidencias_controls, n_h=len(hallazgos)):
                        lista_resultados_columna.controls.append(
                            ft.ExpansionTile(
                                title=ft.Text(h_text, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_800),
                                subtitle=ft.Text(f"Se encontraron {n_h} coincidencia(s) en la rejilla"),
                                controls=c_ctrls
                            )
                        )
                        lista_resultados_columna.update()
                        page.update()

                    actualizar_ui(agregar_resultado_exito)
                else:
                    def agregar_resultado_vacio(h_text=header_text):
                        lista_resultados_columna.controls.append(
                            ft.ListTile(
                                title=ft.Text(h_text),
                                subtitle=ft.Text("     Ninguno de los registros se encuentran en este boletín.", italic=True)
                            )
                        )
                        lista_resultados_columna.update()
                        page.update()

                    actualizar_ui(agregar_resultado_vacio)

            def fin_exito():
                ultimo_reporte["criterios"] = criterios_a_buscar
                ultimo_reporte["parametros"] = desc_filtro
                ultimo_reporte["boletines"] = resultados_acumulados

                pb_progreso.value = 1.0
                lbl_estado.value = f"¡Búsqueda finalizada! Se procesaron {total} boletines para {len(criterios_a_buscar)} registro(s)."
                btn_exportar_pdf.visible = True
                page.update()

            actualizar_ui(fin_exito)

        except Exception as ex:
            def mostrar_error(err=str(ex)):
                lbl_estado.value = f"Ocurrió un error: {err}"
                lbl_estado.color = ft.Colors.RED_700
                page.update()
            actualizar_ui(mostrar_error)

        finally:
            def desbloquear():
                pb_progreso.visible = False
                bloquear_interfaz(False)
                page.update()
            actualizar_ui(desbloquear)

    def ejecutar_busqueda(e):
        # Si el usuario escribió algo en las cajas pero olvidó darle clic a "Agregar", lo agregamos automáticamente
        if txt_expediente.value.strip() or txt_nombre.value.strip():
            agregar_criterio()

        if not criterios_lista:
            mostrar_mensaje(
                ft.SnackBar(
                    ft.Text("Agrega al menos un expediente o nombre a la rejilla antes de buscar."),
                    bgcolor=ft.Colors.RED_700
                )
            )
            return

        btn_exportar_pdf.visible = False
        lista_resultados_columna.controls.clear()
        lbl_estado.color = ft.Colors.BLUE_600
        lbl_estado.value = "Iniciando conexión con el Poder Judicial..."
        pb_progreso.visible = True
        pb_progreso.value = None

        bloquear_interfaz(True)
        page.update()

        # Pasamos una copia de la lista al hilo de trabajo
        threading.Thread(target=tarea_busqueda_hilo, args=(list(criterios_lista),), daemon=True).start()

    async def salir_aplicacion(e):
        await page.window.destroy()

    # Botonera Principal
    btn_buscar = ft.FilledButton(
        "Iniciar Búsqueda",
        icon=ft.Icons.SEARCH,
        on_click=ejecutar_busqueda,
        bgcolor=ft.Colors.BLUE_700,
        color=ft.Colors.WHITE
    )
    btn_exportar_pdf = ft.FilledButton(
        "Exportar a PDF",
        icon=ft.Icons.PICTURE_AS_PDF,
        on_click=solicitar_exportar_pdf,
        bgcolor=ft.Colors.DEEP_ORANGE_700,
        color=ft.Colors.WHITE,
        visible=False
    )
    btn_limpiar = ft.OutlinedButton("Nueva Búsqueda", icon=ft.Icons.REFRESH, on_click=limpiar_campos)
    btn_salir = ft.OutlinedButton(
        content=ft.Text("Salir"),
        icon=ft.Icons.EXIT_TO_APP,
        on_click=salir_aplicacion,
        style=ft.ButtonStyle(color=ft.Colors.RED_700)
    )

    # Panel de Captura Estructurado
    panel_captura = ft.Container(
        content=ft.Column([
            ft.Text(
                "Desarrollado por Enrique Montoya Zeferino",
                size=11,
                italic=True,
                color=ft.Colors.GREY_600
            ),
            ft.Text("Buscador del Boletín Judicial CDMX", size=22, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_900),
            
            # Fila de captura rápida + botón Agregar
            ft.Row([
                txt_expediente,
                txt_nombre,
                btn_agregar
            ], alignment=ft.MainAxisAlignment.CENTER, spacing=12),

            # Rejilla de criterios acumulados
            contenedor_rejilla,
            
            ft.Container(height=5),
            # Controles de rango / cantidad de boletines
            ft.Row([
                txt_limite,
                chk_fechas,
                ft.Row([txt_fecha_ini, btn_cal_ini], spacing=2),
                ft.Row([txt_fecha_fin, btn_cal_fin], spacing=2)
            ], alignment=ft.MainAxisAlignment.CENTER, spacing=15, vertical_alignment=ft.CrossAxisAlignment.CENTER),

            ft.Container(height=5),

            ft.Row([btn_buscar, btn_exportar_pdf, btn_limpiar, btn_salir], alignment=ft.MainAxisAlignment.CENTER, spacing=15),

            ft.Column([
                lbl_estado,
                pb_progreso
            ], alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=5),
            ft.Column([
                lbl_estado,
                pb_progreso,
                banner_notificacion
            ], alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=5)
        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8),
        padding=15,
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
        border_radius=12,
        margin=ft.margin.Margin(0, 0, 0, 10)
    )

    page.add(
        panel_captura,
        resultados_container
    )


if __name__ == "__main__":
    ft.run(main)