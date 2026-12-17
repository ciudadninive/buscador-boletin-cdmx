import json
import os
import re
import time
import urllib.parse
from datetime import datetime, timezone
import requests
import boto3
from botocore.config import Config
from urllib3.exceptions import InsecureRequestWarning

requests.urllib3.disable_warnings(InsecureRequestWarning)

SESSION = requests.Session()

URL_BASE = "https://consultabpj.poderjudicialcdmx.gob.mx:2096/consultaboletinpjcdmx"
URL_FILTRAR = f"{URL_BASE}/filtrar"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9"
}

# --- CONFIGURACIÓN CLOUDFLARE R2 ---
R2_ENDPOINT_URL = os.environ.get("R2_ENDPOINT_URL", "").strip()
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
R2_BUCKET_NAME = os.environ.get("R2_BUCKET_NAME", "").strip()

PREFIJO_BOLETINES = "boletin_cdmx/boletines"
KEY_CATALOGO = "boletin_cdmx/catalogo.json"
KEY_SOLICITUDES = "boletin_cdmx/solicitudes.json"
KEY_ESTADO = "boletin_cdmx/estado_recolector.json"

INTERVALO_POLL_SEGUNDOS = int(os.environ.get("INTERVALO_RECOLECTOR_SEG", "10"))

if not all([R2_ENDPOINT_URL, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME]):
    raise RuntimeError("Faltan variables de entorno de R2: R2_ENDPOINT_URL, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME")

s3_client = boto3.client(
    "s3",
    endpoint_url=R2_ENDPOINT_URL,
    aws_access_key_id=R2_ACCESS_KEY_ID,
    aws_secret_access_key=R2_SECRET_ACCESS_KEY,
    config=Config(signature_version="s3v4"),
    region_name="auto"
)


def escribir_estado(estado: str, detalle: str = "", solicitud_id: str = None):
    payload = {
        "estado": estado,
        "detalle": detalle,
        "solicitud_id": solicitud_id,
        "actualizado_en": datetime.now(timezone.utc).isoformat()
    }
    s3_client.put_object(
        Bucket=R2_BUCKET_NAME,
        Key=KEY_ESTADO,
        Body=json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json"
    )


def peticion_con_reintentos(metodo, url, max_intentos=4, **kwargs):
    for intento in range(1, max_intentos + 1):
        try:
            if metodo.lower() == "get":
                response = SESSION.get(url, **kwargs)
            elif metodo.lower() == "post":
                response = SESSION.post(url, **kwargs)
            else:
                raise ValueError(f"Método HTTP no soportado: {metodo}")

            if response.status_code >= 500:
                time.sleep(4 * intento)
                continue

            return response
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            if intento == max_intentos:
                raise e
            time.sleep(4 * intento)

    raise RuntimeError("El servidor del Poder Judicial no responde tras varios reintentos.")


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
    response = peticion_con_reintentos("get", URL_BASE, headers=HEADERS, verify=False, timeout=60)
    response.raise_for_status()
    return extraer_registros_desde_html(response.text, limite=limite)


def obtener_registros_por_rango(fecha_ini: str, fecha_fin: str, traer_todos: bool = True, limite: int = None):
    response_get = peticion_con_reintentos("get", URL_BASE, headers=HEADERS, verify=False, timeout=60)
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
    headers_form["Origin"] = "https://consultabpj.poderjudicialcdmx.gob.mx:2096"

    datos_payload = {
        "_token": token,
        "fechainicial": fecha_ini,
        "fechafinal": fecha_fin,
        "MyTable_length": "-1" if traer_todos else str(limite or 10)
    }

    response_post = peticion_con_reintentos("post", URL_FILTRAR, data=datos_payload, headers=headers_form, verify=False, timeout=60)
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


def cargar_catalogo_actual() -> list:
    try:
        obj = s3_client.get_object(Bucket=R2_BUCKET_NAME, Key=KEY_CATALOGO)
        contenido = obj["Body"].read().decode("utf-8")
        data = json.loads(contenido)
        return data if isinstance(data, list) else []
    except s3_client.exceptions.NoSuchKey:
        return []
    except Exception:
        return []


def guardar_catalogo_actual(catalogo: list):
    s3_client.put_object(
        Bucket=R2_BUCKET_NAME,
        Key=KEY_CATALOGO,
        Body=json.dumps(catalogo, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json"
    )


def construir_clave_r2(fecha: str, url_pdf: str) -> str:
    fecha_limpia = re.sub(r'[^a-zA-Z0-9_-]+', '_', fecha).strip('_')
    nombre_base = urllib.parse.urlparse(url_pdf).path.split("/")[-1] or "boletin.pdf"
    nombre_limpio = re.sub(r'[^a-zA-Z0-9._-]+', '_', nombre_base)
    if not nombre_limpio.lower().endswith(".pdf"):
        nombre_limpio += ".pdf"
    return f"{PREFIJO_BOLETINES}/{fecha_limpia}_{nombre_limpio}"


def recolectar_y_subir(limite: int = 5, fecha_ini: str = None, fecha_fin: str = None, max_boletines: int = None, solicitud_id: str = None):
    escribir_estado(
        "recolectando",
        f"Consultando portal (limite={limite}, rango={fecha_ini}..{fecha_fin}, max={max_boletines})",
        solicitud_id=solicitud_id
    )

    if fecha_ini and fecha_fin:
        registros = obtener_registros_por_rango(fecha_ini, fecha_fin, traer_todos=True)
        if max_boletines is not None and max_boletines > 0:
            registros = registros[:max_boletines]
    else:
        registros = obtener_primeros_n_registros(limite=limite or 5)

    catalogo = cargar_catalogo_actual()
    claves_existentes = {item.get("key_r2") for item in catalogo}
    nuevos_agregados = 0

    for idx, reg in enumerate(registros, start=1):
        fecha = reg["fecha"]
        url_pdf = reg["url_pdf"]
        key_r2 = construir_clave_r2(fecha, url_pdf)

        if key_r2 in claves_existentes:
            print(f"[{idx}/{len(registros)}] Ya existe en R2: {key_r2}")
            continue

        escribir_estado(
            "recolectando",
            f"Descargando boletín {idx}/{len(registros)} ({fecha})...",
            solicitud_id=solicitud_id
        )
        print(f"[{idx}/{len(registros)}] Descargando PDF ({fecha})...")
        resp_pdf = peticion_con_reintentos("get", url_pdf, headers=HEADERS, verify=False, timeout=60)
        resp_pdf.raise_for_status()

        s3_client.put_object(
            Bucket=R2_BUCKET_NAME,
            Key=key_r2,
            Body=resp_pdf.content,
            ContentType="application/pdf",
            ContentDisposition=f'inline; filename="{os.path.basename(key_r2)}"'
        )

        catalogo.append({
            "fecha": fecha,
            "url_origen": url_pdf,
            "key_r2": key_r2,
            "subido_en": datetime.now(timezone.utc).isoformat()
        })
        claves_existentes.add(key_r2)
        nuevos_agregados += 1
        print(f"   -> Subido a R2: {key_r2}")

    guardar_catalogo_actual(catalogo)
    msg = f"Proceso terminado. Boletines nuevos subidos: {nuevos_agregados}. Total en catálogo: {len(catalogo)}."
    print(msg)
    escribir_estado("listo", msg, solicitud_id=solicitud_id)


def _guardar_solicitudes(solicitudes: list):
    recortadas = solicitudes[-50:]
    s3_client.put_object(
        Bucket=R2_BUCKET_NAME,
        Key=KEY_SOLICITUDES,
        Body=json.dumps(recortadas, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json"
    )


def procesar_solicitudes_pendientes():
    try:
        obj = s3_client.get_object(Bucket=R2_BUCKET_NAME, Key=KEY_SOLICITUDES)
        solicitudes = json.loads(obj["Body"].read().decode("utf-8"))
        if not isinstance(solicitudes, list):
            return
    except Exception:
        return

    for sol in solicitudes:
        if sol.get("estado") != "pendiente":
            continue

        sol_id = sol.get("id", "sin-id")
        sol["estado"] = "procesando"
        sol["iniciada_en"] = datetime.now(timezone.utc).isoformat()
        _guardar_solicitudes(solicitudes)

        try:
            modo = sol.get("modo", "cantidad")
            cantidad_raw = sol.get("cantidad")
            cantidad = int(cantidad_raw) if cantidad_raw is not None else None

            if modo == "rango":
                recolectar_y_subir(
                    fecha_ini=sol.get("fecha_ini"),
                    fecha_fin=sol.get("fecha_fin"),
                    max_boletines=cantidad,
                    solicitud_id=sol_id
                )
            else:
                recolectar_y_subir(limite=cantidad or 5, solicitud_id=sol_id)

            sol["estado"] = "completada"
            sol["completada_en"] = datetime.now(timezone.utc).isoformat()
        except Exception as ex:
            sol["estado"] = "error"
            sol["error"] = str(ex)
            escribir_estado("error", str(ex), solicitud_id=sol_id)
            print(f"[Error en solicitud {sol_id}]: {ex}")

        _guardar_solicitudes(solicitudes)


def ejecutar_bucle_continuo():
    print(f"Recolector R2 iniciado en modo continuo (intervalo: {INTERVALO_POLL_SEGUNDOS}s). Ctrl+C para detener.")
    escribir_estado("inactivo", "Recolector local en espera de solicitudes.")
    while True:
        try:
            procesar_solicitudes_pendientes()
        except Exception as ex:
            print(f"[Aviso en ciclo del recolector]: {ex}")
        time.sleep(INTERVALO_POLL_SEGUNDOS)


if __name__ == "__main__":
    ejecutar_bucle_continuo()
    