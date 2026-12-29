import os
import re
import json
import datetime
from collections import Counter
from pathlib import Path
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
CRED_FILE = BASE_DIR / "sidco_credenciales.json"
DEBUG_DIR = BASE_DIR / "debug_sidco"
DEBUG_DIR.mkdir(parents=True, exist_ok=True)

CARPETA_PDFS = Path.home() / "Briefings_Meteorologicos_Respaldo" / "PDFs_SIDCO"
CARPETA_PDFS.mkdir(parents=True, exist_ok=True)

MESES_ES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "oct": 10, "nov": 11, "dic": 12
}


def parsear_fecha_sidco(texto_fecha):
    """Convierte '16 de dic de 2026 16:32', '16-dic-2026' o '16-12-2026' a objeto date."""
    limpio = texto_fecha.replace("\xa0", " ").replace(".", " ").strip()
    limpio = re.sub(r"\bde\b", " ", limpio, flags=re.IGNORECASE)
    m = re.search(r"(\d{1,2})\s*[-/\s]\s*([a-zA-Z]{3,10}|\d{1,2})\s*[-/\s]\s*(\d{4})", limpio)
    if not m:
        return None
    dia = int(m.group(1))
    mes_raw = m.group(2).lower()
    anio = int(m.group(3))
    mes = int(mes_raw) if mes_raw.isdigit() else MESES_ES.get(mes_raw[:3], 0)
    if mes == 0:
        return None
    try:
        return datetime.date(anio, mes, dia)
    except ValueError:
        return None


def extraer_comportamiento_r22(html_ficha):
    """Extrae los indicadores clave del último R22/R22A/R22B que contenga detalle de propagación."""
    soup = BeautifulSoup(html_ficha, "html.parser")
    texto_completo = soup.get_text("\n")

    bloques_r22 = re.findall(
        r"(R22[AB]?[\s\S]{0,3500}?(?=R22[AB]?\b|\Z))",
        texto_completo,
        flags=re.IGNORECASE
    )
    if not bloques_r22:
        return "Sin reporte R22"

    def buscar_campo(bloque, patron):
        m = re.search(patron, bloque, flags=re.IGNORECASE)
        return m.group(1).strip().capitalize() if m else ""

    # Recorrer de atrás hacia adelante y devolver el último bloque que SÍ tenga datos
    for bloque in reversed(bloques_r22):
        vel = buscar_campo(bloque, r"VELOCIDAD DE PROPAGACI[ÓO]N:\s*([^\n]+)")
        inten = buscar_campo(bloque, r"INTENSIDAD DEL FRENTE:\s*([^\n]+)")
        llama = buscar_campo(bloque, r"LONGITUD DE LLAMA:\s*([^\n]+)")
        comb = buscar_campo(bloque, r"COMBUSTIBLE INICIAL:\s*([^\n]+)")

        partes = []
        if vel:
            partes.append(f"Vel: {vel}")
        if inten:
            partes.append(f"Int: {inten}")
        if llama:
            partes.append(f"Llama: {llama}")
        if comb:
            partes.append(f"Comb: {comb}")

        if partes:
            return " | ".join(partes)

    return "R22 sin detalle de propagación"


def normalizar_url_sidco(href):
    if not href or href.startswith("#") or href.lower().startswith("javascript"):
        return ""
    if href.startswith("http"):
        return href
    if href.startswith("/"):
        return f"https://sidco.conaf.cl{href}"
    return f"https://sidco.conaf.cl/reporte/reportes/{href}"


def leer_ficha_por_url(context, href):
    url_abs = normalizar_url_sidco(href)
    if not url_abs:
        return "Sin enlace"
    pag = None
    try:
        pag = context.new_page()
        pag.goto(url_abs, timeout=15000)
        pag.wait_for_load_state("domcontentloaded")
        pag.wait_for_timeout(500)

        # Hacer clic en la pestaña "Bitácora" si existe antes de leer el contenido
        try:
            tab_bitacora = pag.locator(
                "a:has-text('Bitácora'), button:has-text('Bitácora'), li:has-text('Bitácora')"
            ).first
            if tab_bitacora.count() > 0:
                tab_bitacora.click(timeout=3000)
                pag.wait_for_timeout(700)
        except Exception:
            pass

        return extraer_comportamiento_r22(pag.content())
    except Exception:
        return "No disponible"
    finally:
        if pag:
            try:
                pag.close()
            except Exception:
                pass


def leer_archivos_por_url(context, href, fecha_if, nombre_incendio):
    """Revisa únicamente las filas de la tabla de archivos subidos."""
    url_abs = normalizar_url_sidco(href)
    if not url_abs:
        return "Ninguno"
    tipo_informe = "Ninguno"
    pag = None
    try:
        pag = context.new_page()
        pag.goto(url_abs, timeout=12000)
        pag.wait_for_load_state("domcontentloaded")
        pag.wait_for_timeout(400)

        nombres_archivos = pag.evaluate("""() => {
            const lista = [];
            const trs = Array.from(document.querySelectorAll('table tbody tr, table tr'));
            for (const tr of trs) {
                const txtFila = (tr.innerText || '').trim();
                if (!txtFila) continue;
                if (txtFila.includes('Descargar archivo') || /descarg|pdf|aprel|apif/i.test(txtFila)) {
                    const tds = Array.from(tr.querySelectorAll('td'));
                    if (tds.length >= 2) {
                        lista.push((tds[1].innerText || '').trim().toUpperCase());
                    }
                    lista.push(txtFila.toUpperCase());
                }
            }
            if (lista.length === 0) {
                const bodyTxt = (document.body.innerText || '').toUpperCase();
                if (bodyTxt.includes('APREL') || /\bAPIF\b/.test(bodyTxt)) {
                    lista.push(bodyTxt);
                }
            }
            return lista;
        }""")

        tiene_aprel = any("APREL" in n for n in nombres_archivos)
        tiene_apif = any(re.search(r"\bAPIF\b", n) for n in nombres_archivos)

        if tiene_aprel and tiene_apif:
            tipo_informe = "AMBOS"
        elif tiene_apif:
            tipo_informe = "APIF"
        elif tiene_aprel:
            tipo_informe = "APREL"

        if tipo_informe != "Ninguno":
            descargas = pag.locator("a:has-text('Descargar archivo')").all()
            for idx_d, btn_desc in enumerate(descargas):
                try:
                    with pag.expect_download(timeout=7000) as dl_info:
                        btn_desc.click()
                    download = dl_info.value
                    nombre_limpio = re.sub(r"[^\w\-]", "_", nombre_incendio)
                    dest = CARPETA_PDFS / f"{fecha_if}_{nombre_limpio}_{idx_d+1}_{download.suggested_filename}"
                    download.save_as(str(dest))
                except Exception:
                    pass
    except Exception:
        pass
    finally:
        if pag:
            try:
                pag.close()
            except Exception:
                pass
    return tipo_informe


def generar_resumen_estructurado_sidco(eventos, dias_atras=7):
    """Genera bloques estructurados (título, detalle y métricas) y texto plano para la síntesis."""
    if not eventos:
        vacio = f"Sin incendios registrados en los últimos {dias_atras} días en SIDCO."
        return [], vacio

    total = len(eventos)
    sup_total = sum(e["superficie"] for e in eventos)
    extinguidos = sum(1 for e in eventos if e["estado"].lower() == "extinguido")
    activos = total - extinguidos
    menores_1ha = sum(1 for e in eventos if e["superficie"] < 1.0)
    pct_pequenos = round((menores_1ha / total) * 100)

    r22_txt = " ".join(e["comportamiento"].upper() for e in eventos)
    baja_mod = r22_txt.count("LENTA") + r22_txt.count("BAJA") + r22_txt.count("MEDIA")
    alta = r22_txt.count("ALTA") + r22_txt.count("EXTREMA")

    if pct_pequenos >= 70 and baja_mod >= alta:
        perfil = (
            f"Predominan incendios pequeños ({pct_pequenos}% menores a 1 ha) de rápido control y extinción, "
            f"con propagación lenta a moderada e intensidad baja a media."
        )
    elif alta > baja_mod:
        perfil = "Se observa un escenario exigente con focos de propagación rápida e intensidad alta."
    else:
        perfil = "Ocurrencia de magnitud moderada, con focos puntuales de mayor desarrollo y rápida respuesta de control."

    conteo_comunas = Counter(e["comuna"] for e in eventos if e["comuna"])
    top_comunas = ", ".join(f"{com} ({cant})" for com, cant in conteo_comunas.most_common(4))

    mayor = eventos[0]
    con_poligono = [e["nombre"] for e in eventos if e["perimetro"] == "Sí"]
    con_informe = [f"{e['nombre']} [{e['analisis']}]" for e in eventos if e["analisis"] in ("APREL", "APIF", "AMBOS")]

    bloques = [
        {
            "numero": "1",
            "titulo": f"PANORAMA GENERAL ({dias_atras} DÍAS)",
            "color": "#38bdf8",
            "dato_clave": f"{total} incendios | {sup_total:,.2f} ha totales ({extinguidos} extinguidos, {activos} activos/controlados)",
            "detalle": perfil
        },
        {
            "numero": "2",
            "titulo": "RECURRENCIA COMUNAL Y MAYOR SUPERFICIE",
            "color": "#f59e0b",
            "dato_clave": f"Mayor evento: {mayor['nombre']} — {mayor['comuna']} ({mayor['superficie']:,.2f} ha, {mayor['estado']})",
            "detalle": f"Comunas con mayor concentración de focos: {top_comunas}."
        },
        {
            "numero": "3",
            "titulo": "PERÍMETROS Y CARTOGRAFÍA",
            "color": "#10b981",
            "dato_clave": f"{len(con_poligono)} eventos con polígono levantado",
            "detalle": ", ".join(con_poligono) if con_poligono else "Sin polígonos cargados en este período."
        },
        {
            "numero": "4",
            "titulo": "INFORMES TÉCNICOS (APREL / APIF)",
            "color": "#ef4444",
            "dato_clave": f"{len(con_informe)} eventos con análisis técnico cargado",
            "detalle": ", ".join(con_informe) if con_informe else "Sin informes APREL o APIF asociados."
        }
    ]

    texto_plano = "\n".join(
        f"• {b['titulo']}: {b['dato_clave']}. {b['detalle']}" for b in bloques
    )
    return bloques, texto_plano


def sincronizar_sidco_semana(dias_atras=7, progress_callback=None):
    """Analiza los últimos N días desde incendios.php reportando avance porcentual y filtrando APREL/APIF."""
    def reportar(pct, msg):
        if progress_callback:
            progress_callback(pct, msg)

    reportar(3, "Verificando credenciales locales...")
    if not CRED_FILE.exists():
        raise FileNotFoundError(f"Falta {CRED_FILE} con tu usuario y password.")

    creds = json.loads(CRED_FILE.read_text(encoding="utf-8"))
    usuario = creds.get("usuario", "").strip()
    password = creds.get("password", "").strip()
    if not usuario or not password:
        raise ValueError("El archivo sidco_credenciales.json tiene usuario o password vacíos.")

    hoy = datetime.date.today()
    fecha_limite = hoy - datetime.timedelta(days=dias_atras)
    todos_eventos = []

    with sync_playwright() as p:
        reportar(8, "Iniciando navegador en segundo plano...")
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 900})
        page = context.new_page()

        reportar(14, "Autenticando sesión en SIDCO...")
        page.goto("https://sidco.conaf.cl/", timeout=45000)
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(1000)

        if page.locator("input[type='password']").count() > 0:
            user_input = page.locator("input[type='text']:visible, input[type='email']:visible").first
            pass_input = page.locator("input[type='password']:visible").first
            user_input.fill(usuario)
            pass_input.fill(password)

            btn_login = page.locator(
                "button[type='submit'], input[type='submit'], "
                "button:has-text('Ingresar'), button:has-text('Iniciar'), button:has-text('Entrar')"
            ).first
            if btn_login.count() > 0:
                btn_login.click()
            else:
                pass_input.press("Enter")

            page.wait_for_load_state("networkidle", timeout=20000)
            page.wait_for_timeout(1200)

        if page.locator("input[type='password']:visible").count() > 0:
            page.screenshot(path=str(DEBUG_DIR / "1_error_login.png"))
            browser.close()
            raise RuntimeError("SIDCO no aceptó el inicio de sesión. Revisa sidco_credenciales.json.")

        reportar(22, "Abriendo búsqueda de incendios forestales (nuevo SIDCO)...")
        page.goto("https://sidco.conaf.cl/reporte/reportes/incendios.php", timeout=45000)
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(1500)

        # En el nuevo menú: Incendios -> Buscar incendios forestales
        try:
            menu_inc = page.locator("a:has-text('Incendios'), button:has-text('Incendios'), li:has-text('Incendios')").first
            if menu_inc.count() > 0:
                menu_inc.hover(timeout=3000)
                page.wait_for_timeout(400)
                sub_buscar = page.locator("a:has-text('Buscar incendios forestales'), text=/Buscar incendios forestales/i").first
                if sub_buscar.count() > 0 and sub_buscar.is_visible():
                    sub_buscar.click(timeout=5000)
                    page.wait_for_load_state("domcontentloaded")
                    page.wait_for_timeout(1200)
        except Exception:
            pass

        # Si existen inputs de fecha (dd-mm-aaaa) para "Fecha de inicio:", completar últimos N días
        try:
            date_inputs = page.locator("input[type='date'], input[placeholder*='dd-mm-aaaa' i]").all()
            if len(date_inputs) >= 2:
                f_ini_str = fecha_limite.strftime("%Y-%m-%d")
                f_fin_str = hoy.strftime("%Y-%m-%d")
                try:
                    date_inputs[0].fill(f_ini_str)
                    date_inputs[1].fill(f_fin_str)
                except Exception:
                    date_inputs[0].fill(fecha_limite.strftime("%d-%m-%Y"))
                    date_inputs[1].fill(hoy.strftime("%d-%m-%Y"))
        except Exception:
            pass

        btn_buscar = page.locator("button:has-text('Buscar'), input[type='submit'][value*='Buscar' i]").first
        if btn_buscar.count() > 0:
            btn_buscar.click()
            page.wait_for_timeout(3000)

        try:
            page.wait_for_selector("tbody tr td", timeout=20000)
        except Exception:
            pass

        length_select = page.locator("select[name*='length']").first
        if length_select.count() > 0:
            try:
                length_select.select_option(value="-1")
                page.wait_for_timeout(1200)
            except Exception:
                pass

        reportar(28, "Filtrando incendios de los últimos 7 días...")
        filas_extraidas = page.evaluate("""() => {
            const out = [];
            const trs = Array.from(document.querySelectorAll('tbody tr'));
            for (const tr of trs) {
                const tds = Array.from(tr.querySelectorAll('td'));
                if (tds.length < 7) continue;

                // Detectar dinámicamente si FECHA DE INICIO está en tds[0] (nuevo SIDCO) o tds[1] (anterior)
                let off = 0;
                const f0 = (tds[0].innerText || '').trim();
                const f1 = (tds[1].innerText || '').trim();
                if (/\d{1,2}[-/\s](?:[a-zA-Z]{3,10}|\d{1,2})[-/\s]\d{4}/.test(f0)) {
                    off = 0;
                } else if (/\d{1,2}[-/\s](?:[a-zA-Z]{3,10}|\d{1,2})[-/\s]\d{4}/.test(f1)) {
                    off = 1;
                } else {
                    continue;
                }

                const fechaTxt = (tds[off].innerText || '').trim();
                const links = Array.from(tr.querySelectorAll('a, button'));
                let hrefFicha = '';
                let hrefArchivos = '';
                for (const a of links) {
                    const txt = (a.innerText || a.textContent || '').trim();
                    const tl = txt.toLowerCase();
                    let href = a.getAttribute('href') || a.getAttribute('data-href') || a.getAttribute('data-url') || '';
                    if (!href) {
                        const oc = a.getAttribute('onclick') || '';
                        const mUrl = oc.match(/['"]([^'"]*(?:ficha|archivo|reporte|ver|descarg)[^'"]*)['"]/i);
                        if (mUrl) href = mUrl[1];
                    }
                    if (!hrefFicha && (tl === 'ficha' || tl.includes('ficha'))) hrefFicha = href;
                    if (!hrefArchivos && (tl.includes('archivos') || tl.includes('archivo') || tl.includes('aprel') || tl.includes('apif'))) hrefArchivos = href;
                }
                out.push({
                    fecha: fechaTxt,
                    num: (tds[off + 1] ? tds[off + 1].innerText : '').trim(),
                    nombre: (tds[off + 2] ? tds[off + 2].innerText : '').trim(),
                    empresa: (tds[off + 3] ? tds[off + 3].innerText : '').trim(),
                    comuna: (tds[off + 4] ? tds[off + 4].innerText : '').trim(),
                    estado: (tds[off + 5] ? tds[off + 5].innerText : '').trim(),
                    ha: (tds[off + 6] ? tds[off + 6].innerText : '').trim(),
                    enlaces_txt: tr.innerText || '',
                    href_ficha: hrefFicha,
                    href_archivos: hrefArchivos
                });
            }
            return out;
        }""")

        candidatos = []
        for item in filas_extraidas:
            fecha_if = parsear_fecha_sidco(item["fecha"])
            if fecha_if and fecha_if >= fecha_limite:
                item["fecha_dt"] = fecha_if
                candidatos.append(item)

        total_cand = len(candidatos)
        for idx, item in enumerate(candidatos, start=1):
            pct_actual = 30 + int((idx / max(total_cand, 1)) * 66)
            reportar(pct_actual, f"Analizando ficha R22 e informes ({idx} de {total_cand})...")

            fecha_if = item["fecha_dt"]
            num_if = item["num"]
            nombre_raw = item["nombre"]
            nombre_completo = f"{num_if} - {nombre_raw}" if num_if else nombre_raw

            sup_txt = item["ha"].replace(",", ".")
            try:
                superficie = float(re.sub(r"[^\d.]", "", sup_txt) or 0)
            except ValueError:
                superficie = 0.0

            tiene_perimetro = "Sí" if ("Descargar polígono" in item["enlaces_txt"] or "Descargar KMZ" in item["enlaces_txt"]) else "No"

            comportamiento = leer_ficha_por_url(context, item["href_ficha"])
            tipo_informe = leer_archivos_por_url(context, item["href_archivos"], fecha_if, nombre_completo)

            todos_eventos.append({
                "nombre": f"[{fecha_if.strftime('%d-%m')}] {nombre_completo}",
                "fecha_iso": fecha_if.isoformat(),
                "comuna": item["comuna"],
                "superficie": superficie,
                "comportamiento": comportamiento,
                "perimetro": tiene_perimetro,
                "estado": item["estado"],
                "analisis": tipo_informe
            })

        browser.close()

    reportar(98, "Consolidando síntesis semanal...")
    todos_eventos.sort(key=lambda x: x["superficie"], reverse=True)
    bloques_resumen, texto_plano = generar_resumen_estructurado_sidco(todos_eventos, dias_atras=dias_atras)

    solo_con_analisis = [
        e for e in todos_eventos
        if e["analisis"] in ("APREL", "APIF", "AMBOS")
    ]
    # Priorizar los informes APREL/APIF más recientes (y a igual fecha, mayor superficie)
    solo_con_analisis.sort(
        key=lambda x: (x.get("fecha_iso", ""), x.get("superficie", 0.0)),
        reverse=True
    )
    reportar(100, "Sincronización completada.")
    return solo_con_analisis, bloques_resumen, texto_plano
