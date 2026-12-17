import io
import os
import re
import json
import time
import uuid
import threading
import traceback
from datetime import datetime, date, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import boto3
from botocore.config import Config
from pypdf import PdfReader, PdfWriter
from fpdf import FPDF
import flet as ft

# --- CONFIGURACIÓN CLOUDFLARE R2 ---
R2_ENDPOINT_URL = os.environ.get("R2_ENDPOINT_URL", "").strip()
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
R2_BUCKET_NAME = os.environ.get("R2_BUCKET_NAME", "").strip()
R2_PUBLIC_URL = os.environ.get("R2_PUBLIC_URL", "").strip().rstrip("/")

KEY_CATALOGO = "boletin_cdmx/catalogo.json"
KEY_SOLICITUDES = "boletin_cdmx/solicitudes.json"
KEY_ESTADO = "boletin_cdmx/estado_recolector.json"
TIEMPO_ESPERA_RECOLECTOR_SEG = int(os.environ.get("TIEMPO_ESPERA_RECOLECTOR_SEG", "180"))

R2_HABILITADO = all([R2_ENDPOINT_URL, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME])

_s3_client = None
if R2_HABILITADO:
    _s3_client = boto3.client(
        "s3",
        endpoint_url=R2_ENDPOINT_URL,
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        config=Config(signature_version="s3v4"),
        region_name="auto"
    )

MESES_ES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12
}


def ahora_mexico() -> datetime:
    try:
        tz = ZoneInfo("America/Mexico_City")
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=-6))
    return datetime.now(tz)


def parsear_fecha_boletin(fecha_str: str):
    if not fecha_str:
        return None
    s = fecha_str.strip()
    m = re.match(r"^(\d{1,2})-([a-zA-Z]{3,4})\.?-(\d{4})$", s)
    if m:
        dia = int(m.group(1))
        mes_txt = m.group(2).lower()[:3]
        anio = int(m.group(3))
        mes = MESES_ES.get(mes_txt)
        if mes:
            try:
                return date(anio, mes, dia)
            except ValueError:
                return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def publicar_pdf_en_nube(pdf_bytes: bytes, nombre_archivo: str, carpeta_sesion: str) -> str:
    clave_objeto = f"boletin_cdmx/{carpeta_sesion}/{nombre_archivo}"

    if R2_HABILITADO and _s3_client is not None:
        _s3_client.put_object(
            Bucket=R2_BUCKET_NAME,
            Key=clave_objeto,
            Body=pdf_bytes,
            ContentType="application/pdf",
            ContentDisposition=f'inline; filename="{nombre_archivo}"'
        )
        if R2_PUBLIC_URL:
            return f"{R2_PUBLIC_URL}/{clave_objeto}"
        return _s3_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": R2_BUCKET_NAME, "Key": clave_objeto},
            ExpiresIn=86400
        )

    dir_local = os.path.join("assets", "descargas", carpeta_sesion)
    os.makedirs(dir_local, exist_ok=True)
    ruta_local = os.path.join(dir_local, nombre_archivo)
    with open(ruta_local, "wb") as f:
        f.write(pdf_bytes)
    return f"/descargas/{carpeta_sesion}/{nombre_archivo}"


def obtener_catalogo_r2() -> list:
    if not R2_HABILITADO or _s3_client is None:
        raise RuntimeError("Faltan variables de entorno de Cloudflare R2 en el servidor.")

    obj = _s3_client.get_object(Bucket=R2_BUCKET_NAME, Key=KEY_CATALOGO)
    contenido = obj["Body"].read().decode("utf-8")
    data = json.loads(contenido)
    if not isinstance(data, list) or not data:
        raise ValueError("El catálogo en R2 está vacío o no es válido.")

    def clave_orden(item):
        f = parsear_fecha_boletin(item.get("fecha", ""))
        return (1, f) if f else (0, date.min)

    return sorted(data, key=clave_orden, reverse=True)


def _deduplicar_catalogo(catalogo: list) -> list:
    unicos = []
    vistas_keys = set()
    for item in catalogo:
        k = item.get("key_r2")
        if k and k in vistas_keys:
            continue
        if k:
            vistas_keys.add(k)
        unicos.append(item)
    return unicos


def rango_cubierto_en_catalogo(fecha_ini: str, fecha_fin: str) -> bool:
    f_ini = parsear_fecha_boletin(fecha_ini)
    f_fin = parsear_fecha_boletin(fecha_fin)
    if not f_ini or not f_fin:
        return False
    if f_ini > f_fin:
        f_ini, f_fin = f_fin, f_ini

    try:
        catalogo = _deduplicar_catalogo(obtener_catalogo_r2())
    except Exception:
        return False

    fechas_validas = [
        f for f in (parsear_fecha_boletin(item.get("fecha", "")) for item in catalogo)
        if f is not None
    ]
    if not fechas_validas:
        return False

    fecha_min_cat = min(fechas_validas)
    fecha_max_cat = max(fechas_validas)
    en_rango = [f for f in fechas_validas if f_ini <= f <= f_fin]

    if not en_rango:
        return False
    if f_ini < fecha_min_cat:
        return False
    if f_fin > fecha_max_cat:
        return False

    return True


def seleccionar_boletines_r2(limite: int = 5, fecha_ini: str = None, fecha_fin: str = None, es_rango: bool = False) -> list:
    unicos = _deduplicar_catalogo(obtener_catalogo_r2())

    if es_rango and fecha_ini and fecha_fin:
        f_ini = parsear_fecha_boletin(fecha_ini)
        f_fin = parsear_fecha_boletin(fecha_fin)
        if not f_ini or not f_fin:
            raise ValueError("Formato de fecha inválido. Usa YYYY-MM-DD.")
        if f_ini > f_fin:
            f_ini, f_fin = f_fin, f_ini

        filtrados = []
        fechas_vistas = set()
        for item in unicos:
            f_bol = parsear_fecha_boletin(item.get("fecha", ""))
            if f_bol and f_ini <= f_bol <= f_fin:
                if f_bol in fechas_vistas:
                    continue
                fechas_vistas.add(f_bol)
                filtrados.append(item)

        if not filtrados:
            raise ValueError(f"No hay boletines en R2 dentro del rango {fecha_ini} al {fecha_fin}.")
        return filtrados

    return unicos[:max(1, limite)]


def encolar_solicitud_r2(usar_rango: bool, cantidad: int = None, fecha_ini: str = None, fecha_fin: str = None) -> str:
    sol_id = uuid.uuid4().hex[:8]
    if not R2_HABILITADO or _s3_client is None:
        return sol_id

    try:
        obj = _s3_client.get_object(Bucket=R2_BUCKET_NAME, Key=KEY_SOLICITUDES)
        solicitudes = json.loads(obj["Body"].read().decode("utf-8"))
        if not isinstance(solicitudes, list):
            solicitudes = []
    except Exception:
        solicitudes = []

    solicitudes.append({
        "id": sol_id,
        "modo": "rango" if usar_rango else "cantidad",
        "cantidad": None if usar_rango else max(1, cantidad or 5),
        "fecha_ini": fecha_ini,
        "fecha_fin": fecha_fin,
        "estado": "pendiente",
        "creada_en": ahora_mexico().isoformat()
    })

    _s3_client.put_object(
        Bucket=R2_BUCKET_NAME,
        Key=KEY_SOLICITUDES,
        Body=json.dumps(solicitudes, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json"
    )
    return sol_id


def consultar_estado_solicitud_r2(sol_id: str) -> dict:
    if not R2_HABILITADO or _s3_client is None:
        return {}
    try:
        obj = _s3_client.get_object(Bucket=R2_BUCKET_NAME, Key=KEY_SOLICITUDES)
        solicitudes = json.loads(obj["Body"].read().decode("utf-8"))
        if isinstance(solicitudes, list):
            for s in solicitudes:
                if s.get("id") == sol_id:
                    return s
    except Exception:
        pass
    return {}


def leer_estado_recolector_r2() -> dict:
    if not R2_HABILITADO or _s3_client is None:
        return {}
    try:
        obj = _s3_client.get_object(Bucket=R2_BUCKET_NAME, Key=KEY_ESTADO)
        data = json.loads(obj["Body"].read().decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def descargar_pdf_r2(key_r2: str) -> bytes:
    if not R2_HABILITADO or _s3_client is None:
        raise RuntimeError("Cliente R2 no inicializado.")
    obj = _s3_client.get_object(Bucket=R2_BUCKET_NAME, Key=key_r2)
    return obj["Body"].read()


def _limpiar_texto_fpdf(texto: str, max_palabra: int = 85) -> str:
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


def guardar_pagina_coincidencia(pdf_bytes: bytes, num_pagina: int, fecha_publicacion: str, identificador_archivo: str, carpeta_sesion: str) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    writer.add_page(reader.pages[num_pagina - 1])

    buffer_pagina = io.BytesIO()
    writer.write(buffer_pagina)
    pagina_bytes = buffer_pagina.getvalue()

    id_limpio = re.sub(r'[\\/*?:"<>|\s]+', '_', identificador_archivo).strip('_')
    fecha_limpia = fecha_publicacion.replace(".", "").replace(" ", "_")
    nombre_archivo = f"Coincidencia_{id_limpio}_Pag_{num_pagina}_{fecha_limpia}.pdf"

    return publicar_pdf_en_nube(pagina_bytes, nombre_archivo, carpeta_sesion)


def generar_reporte_pdf_bytes(criterios: list, parametros_filtro: str, resultados_boletines: list) -> bytes:
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(13, 71, 161)
    pdf.cell(0, 10, "Reporte de Búsqueda - Boletín Judicial CDMX", new_x="LMARGIN", new_y="NEXT", align="C")

    pdf.set_font("Helvetica", "I", 9)
    pdf.set_text_color(100, 100, 100)
    fecha_emision = ahora_mexico().strftime("%d/%m/%Y %H:%M:%S")
    meta_texto = _limpiar_texto_fpdf(f"Generado el: {fecha_emision} (CDMX) | {parametros_filtro}")
    pdf.cell(0, 6, meta_texto, new_x="LMARGIN", new_y="NEXT", align="C")
    pdf.ln(6)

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

    return bytes(pdf.output())


def procesar_pdf_bytes_multiples_criterios(pdf_bytes: bytes, criterios_busqueda: list, fecha_publicacion: str, carpeta_sesion: str):
    reader = PdfReader(io.BytesIO(pdf_bytes))
    paginas = len(reader.pages)
    resultados = []
    numero_boletin = None
    patron_num_boletin = re.compile(r"BOLET[IÍ]N\s+JUDICIAL\s+No\.?\s*(\d+)", re.IGNORECASE)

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
                    if pat_exp.search(linea) and pat_nom.search(bloque_texto):
                        coincide = True
                elif pat_exp:
                    if pat_exp.search(linea):
                        coincide = True
                elif pat_nom:
                    if pat_nom.search(linea):
                        coincide = True

                if coincide:
                    url_pagina = guardar_pagina_coincidencia(
                        pdf_bytes, num_pag, fecha_publicacion, crit["etiqueta"], carpeta_sesion
                    )
                    resultados.append({
                        "criterio": crit["etiqueta"],
                        "pagina": num_pag,
                        "texto_encontrado": bloque_texto,
                        "url_pdf": url_pagina
                    })

    return paginas, resultados, (numero_boletin or "S/N")


def main(page: ft.Page):
    page.title = "Buscador de Expedientes - Boletín Judicial CDMX"
    page.padding = 15
    page.scroll = ft.ScrollMode.AUTO

    carpeta_sesion = getattr(page, "session_id", None) or uuid.uuid4().hex[:12]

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

    def mostrar_mensaje(texto, bgcolor=None):
        if isinstance(texto, ft.SnackBar):
            bgcolor = bgcolor or texto.bgcolor
            texto = texto.content.value if isinstance(texto.content, ft.Text) else str(texto.content)

        txt_notificacion.value = str(texto)
        banner_notificacion.bgcolor = bgcolor or ft.Colors.BLUE_GREY_800
        banner_notificacion.visible = True
        page.update()

        def ocultar():
            time.sleep(5)
            banner_notificacion.visible = False
            page.run_thread(page.update)

        threading.Thread(target=ocultar, daemon=True).start()

    criterios_lista = []
    ultimo_reporte = {
        "criterios": [],
        "parametros": "",
        "boletines": []
    }

    def solicitar_exportar_pdf(e):
        if not ultimo_reporte["boletines"]:
            return
        try:
            lbl_estado.value = "Generando y subiendo reporte PDF..."
            page.update()

            fecha_tag = ahora_mexico().strftime("%Y%m%d_%H%M%S")
            nombre_reporte = f"Reporte_Boletin_CDMX_{fecha_tag}.pdf"
            pdf_bytes = generar_reporte_pdf_bytes(
                ultimo_reporte["criterios"],
                ultimo_reporte["parametros"],
                ultimo_reporte["boletines"]
            )
            url_descarga = publicar_pdf_en_nube(pdf_bytes, nombre_reporte, carpeta_sesion)

            lbl_estado.value = "¡Reporte PDF listo!"
            btn_descargar_reporte.url = url_descarga
            btn_descargar_reporte.visible = True
            mostrar_mensaje(
                "Reporte PDF generado. Haz clic en 'Descargar Reporte PDF' para abrirlo o guardarlo.",
                bgcolor=ft.Colors.GREEN_800
            )
            page.update()
        except Exception as ex:
            traceback.print_exc()
            mostrar_mensaje(
                f"Error al generar reporte PDF: {ex}",
                bgcolor=ft.Colors.RED_700
            )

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
            ft.DataColumn(ft.Text("#", weight=ft.FontWeight.BOLD, color=ft.Colors.GREY_900)),
            ft.DataColumn(ft.Text("Expediente", weight=ft.FontWeight.BOLD, color=ft.Colors.GREY_900)),
            ft.DataColumn(ft.Text("Nombre / Apellido", weight=ft.FontWeight.BOLD, color=ft.Colors.GREY_900)),
            ft.DataColumn(ft.Text("Acción", weight=ft.FontWeight.BOLD, color=ft.Colors.GREY_900)),
        ],
        rows=[],
        heading_row_height=36,
        heading_row_color=ft.Colors.BLUE_GREY_300,
        data_row_min_height=40,
        data_row_max_height=44,
        column_spacing=24,
    )

    def refrescar_tabla():
        tabla_criterios.rows.clear()
        for idx, item in enumerate(criterios_lista):
            tabla_criterios.rows.append(
                ft.DataRow(
                    color=ft.Colors.BLUE_GREY_50 if idx % 2 == 0 else ft.Colors.BLUE_GREY_100,
                    cells=[
                        ft.DataCell(ft.Text(str(idx + 1), color=ft.Colors.GREY_900, weight=ft.FontWeight.W_600)),
                        ft.DataCell(ft.Text(item["expediente"] or "—", color=ft.Colors.GREY_900, weight=ft.FontWeight.W_700)),
                        ft.DataCell(ft.Text(item["nombre"] or "—", color=ft.Colors.GREY_900, weight=ft.FontWeight.W_600)),
                        ft.DataCell(
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_color=ft.Colors.RED_800,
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
                "Captura al menos un Expediente, un Nombre o ambos para agregar a la rejilla.",
                bgcolor=ft.Colors.ORANGE_800
            )
            return

        for item in criterios_lista:
            if item["expediente"].lower() == exp.lower() and item["nombre"].lower() == nom.lower():
                mostrar_mensaje("Este registro ya se encuentra en la rejilla.")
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

    txt_expediente.on_submit = agregar_criterio
    txt_nombre.on_submit = agregar_criterio

    btn_agregar = ft.FilledButton(
        "Agregar",
        icon=ft.Icons.ADD,
        on_click=agregar_criterio,
        height=38,
        width=125,
        bgcolor=ft.Colors.GREEN_900,
        color=ft.Colors.WHITE
    )
    contenedor_rejilla = ft.Container(
        content=ft.Column([tabla_criterios], scroll=ft.ScrollMode.AUTO),
        height=220,
        width=780,
        bgcolor=ft.Colors.BLUE_GREY_200,
        border=ft.Border.all(1, ft.Colors.BLUE_GREY_400),
        border_radius=8,
        padding=5
    )

    chk_fechas = ft.Checkbox(label="Filtrar por rango de fechas", value=False)
    txt_limite = ft.TextField(
        label="Núm. de boletines",
        value="5",
        width=155,
        text_align=ft.TextAlign.CENTER
    )

    txt_fecha_ini = ft.TextField(
        label="Fecha Inicial",
        hint_text="YYYY-MM-DD",
        value="2026-12-09",
        width=150,
        disabled=True
    )
    txt_fecha_fin = ft.TextField(
        label="Fecha Final",
        hint_text="YYYY-MM-DD",
        value="2026-12-16",
        width=150,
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

    pb_progreso = ft.ProgressBar(width=800, visible=False, value=0)
    lbl_estado = ft.Text("", italic=True, color=ft.Colors.BLUE_700, weight=ft.FontWeight.W_500, size=13)

    lista_resultados_columna = ft.Column(scroll=ft.ScrollMode.AUTO)
    resultados_container = ft.Container(
        content=lista_resultados_columna,
        height=300,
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
        btn_salir.disabled = bloquear
        if chk_fechas.value:
            txt_fecha_ini.disabled = bloquear
            txt_fecha_fin.disabled = bloquear
            btn_cal_ini.disabled = bloquear
            btn_cal_fin.disabled = bloquear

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
        btn_descargar_reporte.visible = False
        banner_notificacion.visible = False

        chk_fechas.value = False
        txt_limite.value = "5"
        txt_limite.disabled = False
        txt_fecha_ini.value = "2026-12-09"
        txt_fecha_ini.disabled = True
        txt_fecha_fin.value = "2026-12-16"
        txt_fecha_fin.disabled = True
        btn_cal_ini.disabled = True
        btn_cal_fin.disabled = True

        lbl_estado.value = ""
        pb_progreso.visible = False
        pb_progreso.value = 0
        lista_resultados_columna.controls.clear()

        page.update()
        page.run_task(txt_expediente.focus)

    def _esperar_solicitud_r2(sol_id: str, err_previo: Exception = None):
        inicio_espera = time.monotonic()

        while (time.monotonic() - inicio_espera) < TIEMPO_ESPERA_RECOLECTOR_SEG:
            estado_sol = consultar_estado_solicitud_r2(sol_id)
            estado_rec = leer_estado_recolector_r2()
            detalle = estado_rec.get("detalle") or estado_sol.get("estado") or "En cola para recolector local..."

            def msg_espera(txt=detalle, transcurrido=int(time.monotonic() - inicio_espera)):
                lbl_estado.color = ft.Colors.BLUE_600
                lbl_estado.value = f"Sincronizando con recolector ({transcurrido}s): {txt}"
                page.update()
            actualizar_ui(msg_espera)

            if estado_sol.get("estado") == "completada":
                return

            if estado_sol.get("estado") == "error":
                raise RuntimeError(estado_sol.get("error") or "Error en el recolector local.")

            time.sleep(3)

        detalle_err = f" Detalle: {err_previo}" if err_previo else ""
        raise RuntimeError(
            f"Tiempo de espera agotado ({TIEMPO_ESPERA_RECOLECTOR_SEG}s) sin respuesta del recolector local. "
            f"Verifica que recolector_r2.py esté ejecutándose en tu equipo.{detalle_err}"
        )

    def _obtener_o_solicitar_boletines(limite: int, f_ini: str, f_fin: str, es_rango: bool):
        if es_rango:
            if rango_cubierto_en_catalogo(f_ini, f_fin):
                try:
                    return seleccionar_boletines_r2(limite=limite, fecha_ini=f_ini, fecha_fin=f_fin, es_rango=True)
                except Exception:
                    pass

            sol_id = encolar_solicitud_r2(
                usar_rango=True,
                cantidad=None,
                fecha_ini=f_ini,
                fecha_fin=f_fin
            )
            _esperar_solicitud_r2(sol_id)
            return seleccionar_boletines_r2(limite=limite, fecha_ini=f_ini, fecha_fin=f_fin, es_rango=True)

        sol_id = encolar_solicitud_r2(
            usar_rango=False,
            cantidad=limite,
            fecha_ini=None,
            fecha_fin=None
        )
        try:
            _esperar_solicitud_r2(sol_id)
        except Exception:
            pass
        return seleccionar_boletines_r2(limite=limite, fecha_ini=None, fecha_fin=None, es_rango=False)

    def tarea_busqueda_hilo(criterios_a_buscar: list):
        usar_rango = chk_fechas.value
        f_ini = txt_fecha_ini.value.strip() if usar_rango else None
        f_fin = txt_fecha_fin.value.strip() if usar_rango else None
        es_rango_activo = bool(usar_rango and f_ini and f_fin)
        limite = int(txt_limite.value) if txt_limite.value.isdigit() and int(txt_limite.value) > 0 else 5

        resultados_acumulados = []
        controles_resultados = []
        desc_filtro = (
            f"Rango R2: {f_ini} al {f_fin} (todos los boletines del rango)"
            if es_rango_activo
            else f"Últimos {limite} boletines publicados"
        )

        try:
            def msg_ini():
                lbl_estado.color = ft.Colors.BLUE_600
                lbl_estado.value = (
                    f"Verificando rango {f_ini} al {f_fin} en catálogo R2..."
                    if es_rango_activo
                    else f"Consultando los últimos {limite} boletines publicados..."
                )
                page.update()
            actualizar_ui(msg_ini)

            registros = _obtener_o_solicitar_boletines(
                limite=limite, f_ini=f_ini, f_fin=f_fin, es_rango=es_rango_activo
            )
            total = len(registros)

            for idx, reg in enumerate(registros, start=1):
                porcentaje = (idx - 1) / total
                fecha_bol = reg.get("fecha", "S/F")
                key_r2 = reg.get("key_r2", "")

                def progreso_step(i=idx, p=porcentaje, f=fecha_bol):
                    pb_progreso.value = p
                    lbl_estado.value = f"Leyendo boletín {i} de {total} ({f}) desde R2... [{int(p * 100)}%]"
                    page.update()
                actualizar_ui(progreso_step)

                pdf_bytes = descargar_pdf_r2(key_r2)
                paginas, hallazgos, num_boletin = procesar_pdf_bytes_multiples_criterios(
                    pdf_bytes, criterios_a_buscar, fecha_bol, carpeta_sesion
                )

                resultados_acumulados.append({
                    "consecutivo": idx,
                    "numero": num_boletin,
                    "fecha": fecha_bol,
                    "paginas": paginas,
                    "hallazgos": hallazgos
                })

                header_text = f"{idx}) Fecha de publicación: {fecha_bol} [ Boletín No. {num_boletin} ] (Total páginas: {paginas})"

                if hallazgos:
                    coincidencias_controls = []
                    for h_idx, item in enumerate(hallazgos, start=1):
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
                                            content=ft.Text("📄 Abrir esta página (PDF)"),
                                            url=item["url_pdf"]
                                        )
                                    ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                                    ft.Text(item["texto_encontrado"], font_family="Consolas", size=12)
                                ]),
                                padding=10,
                                bgcolor=ft.Colors.GREY_100,
                                border_radius=8
                            )
                        )

                    controles_resultados.append(
                        ft.ExpansionTile(
                            title=ft.Text(header_text, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_800),
                            subtitle=ft.Text(f"Se encontraron {len(hallazgos)} coincidencia(s) en la rejilla"),
                            controls=coincidencias_controls
                        )
                    )
                else:
                    controles_resultados.append(
                        ft.ListTile(
                            title=ft.Text(header_text),
                            subtitle=ft.Text("     Ninguno de los registros se encuentran en este boletín.", italic=True)
                        )
                    )

            def fin_exito():
                lista_resultados_columna.controls = controles_resultados
                ultimo_reporte["criterios"] = criterios_a_buscar
                ultimo_reporte["parametros"] = desc_filtro
                ultimo_reporte["boletines"] = resultados_acumulados

                pb_progreso.value = 1.0
                lbl_estado.color = ft.Colors.GREEN_700
                alcance_txt = f"dentro del rango {f_ini} al {f_fin}" if es_rango_activo else "más recientes"
                lbl_estado.value = (
                    f"¡Búsqueda finalizada! Se encontraron y procesaron {total} boletines {alcance_txt} "
                    f"para {len(criterios_a_buscar)} registro(s)."
                )
                btn_exportar_pdf.visible = True
                page.update()

            actualizar_ui(fin_exito)

        except Exception as ex:
            traceback.print_exc()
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
        if txt_expediente.value.strip() or txt_nombre.value.strip():
            agregar_criterio()

        if not criterios_lista:
            mostrar_mensaje(
                "Agrega al menos un expediente o nombre a la rejilla antes de buscar.",
                bgcolor=ft.Colors.RED_700
            )
            return

        btn_exportar_pdf.visible = False
        btn_descargar_reporte.visible = False
        lista_resultados_columna.controls.clear()
        lbl_estado.color = ft.Colors.BLUE_600
        lbl_estado.value = "Conectando con el repositorio de boletines en R2..."
        pb_progreso.visible = True
        pb_progreso.value = None

        bloquear_interfaz(True)
        page.update()

        threading.Thread(target=tarea_busqueda_hilo, args=(list(criterios_lista),), daemon=True).start()

    panel_salida = ft.Container(
        content=ft.Column([
            ft.Icon(ft.Icons.EXIT_TO_APP, size=48, color=ft.Colors.BLUE_900),
            ft.Text("Has salido de la sesión del buscador", size=20, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_900),
            ft.Text(
                "Los datos de tu sesión actual se limpiaron. Puedes cerrar esta pestaña del navegador o volver a iniciar.",
                size=13,
                color=ft.Colors.GREY_700,
                text_align=ft.TextAlign.CENTER
            ),
            ft.Container(height=8),
            ft.FilledButton(
                "Volver al Buscador",
                icon=ft.Icons.LOGIN,
                bgcolor=ft.Colors.BLUE_700,
                color=ft.Colors.WHITE,
                on_click=lambda e: _volver_a_aplicacion()
            )
        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8),
        padding=40,
        alignment=ft.Alignment.CENTER,
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
        border_radius=12,
        visible=False
    )

    def _salir_aplicacion(e=None):
        limpiar_campos()
        panel_captura.visible = False
        resultados_container.visible = False
        panel_salida.visible = True
        page.update()

    def _volver_a_aplicacion():
        panel_salida.visible = False
        panel_captura.visible = True
        resultados_container.visible = True
        page.update()
        page.run_task(txt_expediente.focus)

    btn_buscar = ft.FilledButton(
        "Iniciar Búsqueda",
        icon=ft.Icons.SEARCH,
        on_click=ejecutar_busqueda,
        bgcolor=ft.Colors.BLUE_700,
        color=ft.Colors.WHITE
    )
    btn_exportar_pdf = ft.FilledButton(
        "Generar Reporte PDF",
        icon=ft.Icons.PICTURE_AS_PDF,
        on_click=solicitar_exportar_pdf,
        bgcolor=ft.Colors.DEEP_ORANGE_700,
        color=ft.Colors.WHITE,
        visible=False
    )
    btn_descargar_reporte = ft.FilledButton(
        "Descargar Reporte PDF",
        icon=ft.Icons.DOWNLOAD,
        bgcolor=ft.Colors.GREEN_700,
        color=ft.Colors.WHITE,
        visible=False
    )
    btn_limpiar = ft.OutlinedButton("Nueva Búsqueda", icon=ft.Icons.REFRESH, on_click=limpiar_campos)
    btn_salir = ft.OutlinedButton(
        "Salir",
        icon=ft.Icons.EXIT_TO_APP,
        height=34,
        on_click=_salir_aplicacion
    )

    fila_encabezado = ft.Stack([
        ft.Container(
            content=ft.Column([
                ft.Text(
                    "Desarrollado por Enrique Montoya Zeferino",
                    size=11,
                    italic=True,
                    color=ft.Colors.GREY_600,
                    text_align=ft.TextAlign.CENTER
                ),
                ft.Text(
                    "Buscador del Boletín Judicial CDMX",
                    size=22,
                    weight=ft.FontWeight.BOLD,
                    color=ft.Colors.BLUE_900,
                    text_align=ft.TextAlign.CENTER
                ),
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=2),
            alignment=ft.Alignment.CENTER,
            width=float("inf"),
        ),
        ft.Container(
            content=btn_salir,
            alignment=ft.Alignment.TOP_RIGHT,
        )
    ])

    fila_filtros = ft.Container(
        content=ft.Row([
            txt_limite,
            chk_fechas,
            ft.Row([txt_fecha_ini, btn_cal_ini], spacing=0),
            ft.Row([txt_fecha_fin, btn_cal_fin], spacing=0)
        ], alignment=ft.MainAxisAlignment.CENTER, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER, wrap=False, scroll=ft.ScrollMode.AUTO),
    )

    panel_captura = ft.Container(
        content=ft.Column([
            fila_encabezado,
            ft.Divider(height=12, color=ft.Colors.BLUE_GREY_300),
            ft.Row([
                txt_expediente,
                txt_nombre,
                btn_agregar
            ], alignment=ft.MainAxisAlignment.CENTER, spacing=12, wrap=True),
            contenedor_rejilla,
            ft.Container(height=5),
            fila_filtros,
            ft.Container(height=5),
            ft.Row([btn_buscar, btn_exportar_pdf, btn_descargar_reporte, btn_limpiar], alignment=ft.MainAxisAlignment.CENTER, spacing=15, wrap=True),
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
        resultados_container,
        panel_salida
    )


if __name__ == "__main__":
    puerto = int(os.environ.get("PORT", 8080))
    os.makedirs("assets", exist_ok=True)
    ft.run(
        main,
        view=ft.AppView.WEB_BROWSER,
        host="0.0.0.0",
        port=puerto,
        assets_dir="assets"
    )