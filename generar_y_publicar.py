import os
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
    urls_paso2_del_dia,
    info_semana_iso,
    extraer_alertas_y_sinoptica_dmc,
    analizar_boton_rojo_conaf,
    analizar_dinamica_vientos_chile,
    analizar_mapas_sapif,
    get_gdrive_service,
    obtener_o_crear_carpeta_fecha_drive,
    subir_contenido_drive_temporal,
)

app = Flask(__name__)


def main():
    hoy = datetime.date.today()
    fecha_str = hoy.strftime("%Y-%m-%d")
    semana, rango_semana = info_semana_iso(hoy)
    url_br, url_pi = urls_paso2_del_dia(fecha_str)

    print("1/4 Analizando DMC...")
    bloques_dmc, alertas_corto = extraer_alertas_y_sinoptica_dmc(force=True)

    print("2/4 Analizando Botón Rojo y Pronóstico...")
    bloques_br, sectores_corto = analizar_boton_rojo_conaf(force=True)

    print("3/4 Analizando Vientos (Windy / Open-Meteo)...")
    bloques_windy = analizar_dinamica_vientos_chile(force=True, regiones_criticas=sectores_corto)

    print("4/4 Analizando SAPIF...")
    bloques_sapif = analizar_mapas_sapif(force=True, regiones_criticas=sectores_corto)

    data = {
        "bloques_dmc": bloques_dmc,
        "alertas_dmc_corto": alertas_corto,
        "bloques_br": bloques_br,
        "sectores_corto": sectores_corto,
        "bloques_windy": bloques_windy,
        "bloques_sapif": bloques_sapif,
        "incendios_lista": [],
        "bloques_sidco": [],
        "resumen_sidco_texto": "",
        "conclusion_nota": "",
        "conclusion_resumen": {
            "cSectores": sectores_corto or "Sin sectores críticos procesados.",
            "cIgnicion": f"Foco principal: {sectores_corto}" if sectores_corto else "Sin focos críticos destacados hoy.",
            "cComportamiento": "Revisar pestaña 03 (Windy) y 04 (SAPIF) para el detalle operativo del día.",
            "cContexto": "Sin datos SIDCO / GEPRIF sincronizados aún.",
        },
        "conclusion_html": "",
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

    # Subir respaldo diario a Google Drive si hay credenciales configuradas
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
