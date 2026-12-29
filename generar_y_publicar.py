import os
import re
import html
import datetime
from flask import Flask, render_template_string

from briefing_server import (
    CONFIG,
    SHARED_CSS,
    APREL_LOGO_LEFT_URI,
    APREL_LOGO_RIGHT_URI,
    CREATOR_MARK_URI,
    REPORTE_ARCHIVO_HTML,
    MAP_SHOTS,
    SIDCO_EXTRACTOR_AVAILABLE,
    urls_paso2_del_dia,
    info_semana_iso,
    extraer_alertas_y_sinoptica_dmc,
    analizar_boton_rojo_conaf,
    analizar_dinamica_vientos_chile,
    analizar_mapas_sapif,
    construir_bloques_sidco_mejorados,
    get_gdrive_service,
    obtener_o_crear_carpeta_fecha_drive,
    subir_contenido_drive_temporal,
)

if SIDCO_EXTRACTOR_AVAILABLE:
    from sidco_extractor import sincronizar_sidco_semana, generar_resumen_estructurado_sidco

app = Flask(__name__)


def _esc(s):
    return html.escape(str(s or ""))


def _extraer_viento_dominante(wind_detalle):
    txt = str(wind_detalle or "")
    m = re.search(r"Viento dominante hoy\s*\(([^)]+)\):\s*([^\n\.]+)", txt, flags=re.IGNORECASE)
    if m:
        return f"{m.group(2).strip()} ({m.group(1).strip()})"
    m2 = re.search(r"Viento dominante hoy[^:]*:\s*([^\n\.]+)", txt, flags=re.IGNORECASE)
    return m2.group(1).strip() if m2 else "brisa local de superficie"


def _construir_conclusion_html(bloques_dmc, bloques_br, bloques_windy, bloques_sapif, bloques_sidco):
    dias = (bloques_br[0].get("items_dias") if bloques_br and isinstance(bloques_br[0], dict) else None) or []

    # 1) Sectores críticos de hoy y alertas DMC
    hoy_br = dias[0] if dias else None
    hoy_top = (hoy_br.get("regs_items") or [])[:2] if hoy_br else []
    if hoy_top:
        det_hoy = " y ".join(f"<b>{_esc(r.get('region'))}</b> ({_esc(r.get('sectores'))})" for r in hoy_top)
        ign_html = f'<p class="conc-summary-text">Hoy la mayor probabilidad de inicio se concentra en {det_hoy}.</p>'
    else:
        ign_html = '<p class="conc-summary-text">No se detectan focos de ignición críticos para hoy en el eje Coquimbo al sur.</p>'

    alertas_cards = (bloques_dmc[1].get("tarjetas") if len(bloques_dmc) > 1 and isinstance(bloques_dmc[1], dict) else None) or []
    dmc_res = " · ".join(f"{t.get('titulo')} ({t.get('dato_clave')})" for t in alertas_cards[:4]) if alertas_cards else "Sin alertas DMC vigentes"
    ign_html += f'<div class="conc-row warn"><span class="conc-label">Alertas meteorológicas clave</span><span>{_esc(dmc_res)}</span></div>'
    ign_html += '<div class="conc-callout">Ventana crítica de vigilancia y despacho: 14:00 a 19:00 hrs.</div>'

    # 2) Tabla de sectores más críticos por día (5 días)
    if dias:
        filas_html = []
        for d in dias:
            top_r = (d.get("regs_items") or [])[:2]
            if top_r:
                regs_txt = " · ".join(f"{r.get('region')} ({r.get('sectores')})" for r in top_r)
                max_pig = top_r[0].get("pi", "-")
                min_hc = top_r[0].get("hcfm", "-")
            else:
                regs_txt = d.get("principal") or "Sin foco crítico"
                max_pig, min_hc = "-", "-"
            es_peak = bool(d.get("es_peak"))
            badge_txt = str(d.get("peak_badge") or "Peak").replace("MÁS CRÍTICO · ", "")
            badge_html = f' <span class="day-badge-peak" style="margin-left:4px;">{_esc(badge_txt)}</span>' if es_peak else ""
            filas_html.append(
                f'<tr class="{"peak" if es_peak else ""}">'
                f'<td class="dia">{_esc(d.get("fecha"))}{badge_html}</td>'
                f'<td>{_esc(regs_txt)}</td>'
                f'<td style="white-space:nowrap; font-size:0.73rem;">PIG <b>{_esc(max_pig)}</b><br>HCFM <b>{_esc(min_hc)}</b></td>'
                f'</tr>'
            )
        tabla_dias_html = (
            '<table class="conc-table"><thead><tr><th>Día</th><th>Regiones / Sectores foco</th><th>Riesgo máx.</th></tr></thead>'
            f'<tbody>{"".join(filas_html)}</tbody></table>'
        )
    else:
        tabla_dias_html = '<div class="conc-empty">Sin datos diarios procesados aún (Paso 02).</div>'

    # 3) Comportamiento esperado del fuego
    wind0 = (bloques_windy[0].get("detalle") if bloques_windy and isinstance(bloques_windy[0], dict) else "") or ""
    dir_txt = _extraer_viento_dominante(wind0)
    items_puelche = (bloques_windy[1].get("items_puelche") if len(bloques_windy) > 1 and isinstance(bloques_windy[1], dict) else None) or []
    dc_alto = bool(bloques_sapif and bloques_sapif[0].get("nota") and re.search(r"alto/muy alto", bloques_sapif[0]["nota"], re.I))
    cl_alta = bool(len(bloques_sapif) > 1 and bloques_sapif[1].get("nota") and re.search(r"Interacción crítica|Capa límite alta", bloques_sapif[1]["nota"], re.I))
    sin_lluvia = bool(len(bloques_sapif) > 2 and bloques_sapif[2].get("nota") and re.search(r"Sin lluvia", bloques_sapif[2]["nota"], re.I))

    comp_narr = (
        "Escenario exigente: combustible grueso (DC elevado) y fino disponibles para propagación intensa y liquidación lenta."
        if dc_alto
        else "Propagación guiada principalmente por el combustible fino (pasto y matorral) y el viento en superficie."
    )
    puelche_txt = f" + <b>puelche seco</b> en {_esc(items_puelche[0].get('region'))} ({_esc(items_puelche[0].get('viento'))}, {_esc(items_puelche[0].get('hr'))})." if items_puelche else "."
    bullets = [f"<b>Viento y dirección:</b> domina {_esc(dir_txt)}{puelche_txt}"]
    if cl_alta:
        bullets.append("<b>Mezcla vertical:</b> capa límite alta en la tarde; posible refuerzo de ráfagas desde altura hacia superficie.")
    if sin_lluvia:
        bullets.append("<b>Disponibilidad de combustible:</b> sin recuperación por lluvia en los sectores críticos; el combustible fino se mantiene disponible.")
    comp_html = f'<p class="conc-summary-text">{_esc(comp_narr)}</p><ul class="conc-bullets">{"".join(f"<li>{b}</li>" for b in bullets)}</ul>'

    # 4) Contexto semanal e histórico (SIDCO / GEPRIF)
    ctx_rows = []
    if bloques_sidco:
        det_pan = str(bloques_sidco[0].get("detalle") or "")
        m_res = re.search(r"En resumen:\s*([^\n]+)", det_pan, flags=re.IGNORECASE)
        if m_res:
            ctx_rows.append(f'<p class="conc-summary-text">En resumen: {_esc(m_res.group(1).strip())}</p>')
        b_rank = next((b for b in bloques_sidco if str(b.get("numero")) == "3"), None)
        if b_rank and b_rank.get("dato_clave"):
            ctx_rows.append(
                f'<div class="conc-kpi-line"><span class="conc-kpi-title">Mayor recurrencia regional</span>'
                f'<span class="conc-kpi-val red">{_esc(b_rank.get("dato_clave"))}</span></div>'
            )
    peak_dia = next((d for d in dias if d.get("es_peak")), None)
    pron_txt = ""
    if peak_dia:
        pk_regs = " y ".join(r.get("region", "") for r in (peak_dia.get("regs_items") or [])[:2] if r.get("region"))
        pron_txt = f'Mayor exigencia esperada el <b>{_esc(peak_dia.get("fecha"))}</b>' + (f' con foco en <b>{_esc(pk_regs)}</b>.' if pk_regs else ".")
    elif len(dias) > 1:
        pron_txt = f"Evolución estable sin un día peak marcado en los próximos {len(dias)} días."
    if items_puelche:
        pron_txt += f' Atención a posible <b>puelche seco</b> en {_esc(items_puelche[0].get("region"))}.'
    if pron_txt:
        ctx_rows.append(f'<div class="conc-row warn"><span class="conc-label">Pronóstico próximos días</span><span>{pron_txt}</span></div>')

    ctx_html = "".join(ctx_rows) or '<div class="conc-empty">Sin datos SIDCO / GEPRIF sincronizados aún.</div>'

    return f"""
        <div class="conclusion-cell">
            <div class="conclusion-cell-head"><span>Sectores críticos de hoy y alertas</span><span class="conc-tag">Prioridad</span></div>
            <div class="conclusion-cell-body">{ign_html}</div>
        </div>
        <div class="conclusion-cell">
            <div class="conclusion-cell-head"><span>Sectores más críticos por día</span><span class="conc-tag">5 días</span></div>
            <div class="conclusion-cell-body">{tabla_dias_html}</div>
        </div>
        <div class="conclusion-cell dark">
            <div class="conclusion-cell-head"><span>Comportamiento esperado del fuego</span><span class="conc-tag dark">Síntesis</span></div>
            <div class="conclusion-cell-body">{comp_html}</div>
        </div>
        <div class="conclusion-cell dark">
            <div class="conclusion-cell-head"><span>Contexto semanal e histórico</span><span class="conc-tag dark">SIDCO / GEPRIF</span></div>
            <div class="conclusion-cell-body">{ctx_html}</div>
        </div>
    """


def main():
    hoy = datetime.date.today()
    fecha_str = hoy.strftime("%Y-%m-%d")
    semana, rango_semana = info_semana_iso(hoy)
    url_br, url_pi = urls_paso2_del_dia(fecha_str)

    print("1/5 Analizando DMC...")
    bloques_dmc, alertas_corto = extraer_alertas_y_sinoptica_dmc(force=True)

    print("2/5 Analizando Botón Rojo y Pronóstico...")
    bloques_br, sectores_corto = analizar_boton_rojo_conaf(force=True)

    print("3/5 Analizando Vientos (Windy / Open-Meteo)...")
    bloques_windy = analizar_dinamica_vientos_chile(force=True, regiones_criticas=sectores_corto)

    print("4/5 Analizando SAPIF...")
    bloques_sapif = analizar_mapas_sapif(force=True, regiones_criticas=sectores_corto)

    print("5/5 Sincronizando SIDCO...")
    incendios_lista, bloques_sidco, resumen_sidco_texto = [], [], ""
    if SIDCO_EXTRACTOR_AVAILABLE and os.path.exists("sidco_credenciales.json"):
        try:
            res_sidco = sincronizar_sidco_semana()
            bloques_orig = []
            if isinstance(res_sidco, dict):
                incendios_lista = res_sidco.get("eventos") or []
                bloques_orig = res_sidco.get("bloques_resumen") or []
                resumen_sidco_texto = res_sidco.get("resumen_ejecutivo") or ""
            elif isinstance(res_sidco, (list, tuple)) and len(res_sidco) >= 2:
                incendios_lista = res_sidco[0] or []
                bloques_orig = res_sidco[1] or []
                if len(res_sidco) >= 3:
                    resumen_sidco_texto = res_sidco[2] or ""
            if not bloques_orig and incendios_lista:
                bloques_orig, resumen_sidco_texto = generar_resumen_estructurado_sidco(incendios_lista)
            bloques_sidco = construir_bloques_sidco_mejorados(incendios_lista, bloques_orig, semana_iso=semana)
        except Exception as e:
            print("Aviso SIDCO:", e)
    else:
        print(
            "Aviso SIDCO ->",
            "SIDCO_EXTRACTOR_AVAILABLE:", SIDCO_EXTRACTOR_AVAILABLE,
            "| existe sidco_credenciales.json:", os.path.exists("sidco_credenciales.json"),
        )
        if not SIDCO_EXTRACTOR_AVAILABLE:
            try:
                import sidco_extractor
            except Exception as e_imp:
                print("Error real importando sidco_extractor:", repr(e_imp))

    conclusion_html = _construir_conclusion_html(bloques_dmc, bloques_br, bloques_windy, bloques_sapif, bloques_sidco)

    data = {
        "bloques_dmc": bloques_dmc,
        "alertas_dmc_corto": alertas_corto,
        "bloques_br": bloques_br,
        "sectores_corto": sectores_corto,
        "bloques_windy": bloques_windy,
        "bloques_sapif": bloques_sapif,
        "incendios_lista": incendios_lista,
        "bloques_sidco": bloques_sidco,
        "resumen_sidco_texto": resumen_sidco_texto,
        "conclusion_nota": "",
        "conclusion_resumen": {
            "cSectores": sectores_corto or "Sin sectores críticos procesados.",
            "cIgnicion": f"Foco principal: {sectores_corto}" if sectores_corto else "Sin focos críticos destacados hoy.",
            "cComportamiento": "Revisar pestaña 03 (Windy) y 04 (SAPIF) para el detalle operativo del día.",
            "cContexto": resumen_sidco_texto or "Sin datos SIDCO / GEPRIF sincronizados aún.",
        },
        "conclusion_html": conclusion_html,
    }

    with app.app_context():
        html_final = render_template_string(
            REPORTE_ARCHIVO_HTML,
            config=CONFIG,
            shared_css=SHARED_CSS,
            logo_left=APREL_LOGO_LEFT_URI,
            logo_right=APREL_LOGO_RIGHT_URI,
            creator_mark=CREATOR_MARK_URI,
            fecha=fecha_str,
            semana=semana,
            rango_semana=rango_semana,
            url_br=url_br,
            url_pi=url_pi,
            data=data,
            map_shots=MAP_SHOTS,
        )

    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_final)
    print("index.html generado correctamente.")

    if os.path.exists("credentials.json") and os.path.exists("token.json"):
        service, err = get_gdrive_service()
        if service:
            folder_id = obtener_o_crear_carpeta_fecha_drive(service, CONFIG["gdrive_folder_id"], fecha_str)
            link, err_up = subir_contenido_drive_temporal(
                service, html_final, f"Briefing_SAPIF_{fecha_str}.html", "text/html", folder_id
            )
            print("Respaldo en Drive:", link or err_up)
        else:
            print("Aviso Drive:", err)


if __name__ == "__main__":
    main()
