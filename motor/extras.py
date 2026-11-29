"""
Capas en vivo del mapa (se ejecuta cada hora, después de actualizar.py).
Todo gratis. Cada tarea decide sola si toca actualizarse y, si falla, deja el fichero anterior.

  buques.json          cada hora   AIS de aisstream.io (clave gratis en el secreto AISSTREAM_KEY; sin clave, se salta)
  interferencias.json  cada hora   GPS degradado medido con los aviones de adsb.lol (método de gpsjam.org), 24 h
  ciclones.json        cada hora   ciclones tropicales activos de GDACS
  portaaviones.json    cada 12 h   posición aproximada semanal de USNI News Fleet and Marine Tracker
  satelites.json       cada 12 h   órbitas TLE de CelesTrak
  instalaciones.json   cada 7 días bases militares, aéreas y navales y sitios nucleares de OpenStreetMap
  frentes.json         cada 7 días muros y líneas de frente de OpenStreetMap (p. ej. el muro del Sáhara)
"""
import json, os, re, sys, time, html, datetime as dt
import urllib.request, urllib.parse

UA = "Mozilla/5.0 (compatible; mapa-seguridad-hispanidad/1.0; +https://github.com)"
AQUI = os.path.dirname(os.path.abspath(__file__))
DATOS = os.path.join(AQUI, "..", "datos")
AHORA = dt.datetime.now(dt.timezone.utc)


def ruta(n):
    return os.path.join(DATOS, n)


def leer(n, defecto=None):
    try:
        with open(ruta(n), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return defecto


def escribir(n, obj):
    os.makedirs(DATOS, exist_ok=True)
    tmp = ruta(n) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, ruta(n))


def toca(n, horas):
    """True si el fichero no existe o tiene más de `horas` horas."""
    d = leer(n)
    if not d or "generado" not in d:
        return True
    try:
        g = dt.datetime.fromisoformat(d["generado"].replace("Z", "+00:00"))
        return (AHORA - g).total_seconds() > horas * 3600 - 300
    except Exception:
        return True


def bajar(url, timeout=60, datos=None, cabeceras=None):
    h = {"User-Agent": UA}
    h.update(cabeceras or {})
    req = urllib.request.Request(url, data=datos, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def iso(t=None):
    return (t or AHORA).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- satélites
GRUPOS_SAT = [("stations", "estacion", 30), ("gps-ops", "navegacion", 40), ("galileo", "navegacion", 40),
              ("weather", "meteo", 60), ("resource", "observacion", 160), ("military", "militar", 120),
              ("science", "ciencia", 40), ("sarsat", "comunicaciones", 20)]
HISPANOS = ["PAZ", "SPAINSAT", "HISPASAT", "INGENIO", "SAOCOM", "ARSAT", "PERUSAT", "FASAT", "SSOT", "VRSS",
            "VENESAT", "MEXSAT", "MORELOS", "BOLIVIA", "TUPAC", "FACSAT", "UPMSAT", "XATCOBEO", "ANDESITE"]


def _tle(texto, grupo, vistos, tope):
    lin = [l.rstrip() for l in texto.splitlines() if l.strip()]
    out = []
    for i in range(0, len(lin) - 2, 3):
        n, a, b = lin[i].strip(), lin[i + 1], lin[i + 2]
        if not (a.startswith("1 ") and b.startswith("2 ")) or len(a) != 69 or len(b) != 69:
            continue
        cat = a[2:7].strip()
        if cat in vistos:
            continue
        vistos.add(cat)
        out.append({"n": n, "g": grupo, "l1": a, "l2": b})
        if len(out) >= tope:
            break
    return out


def satelites():
    if not toca("satelites.json", 12):
        return "al día"
    vistos, sats = set(), []
    base = "https://celestrak.org/NORAD/elements/gp.php?"
    for nombre in HISPANOS:
        try:
            sats += _tle(bajar(base + urllib.parse.urlencode({"NAME": nombre, "FORMAT": "tle"}), 40).decode(), "hispano", vistos, 10)
        except Exception as e:
            print("  satélites", nombre, e)
        time.sleep(1)
    for g, grupo, tope in GRUPOS_SAT:
        try:
            sats += _tle(bajar(base + urllib.parse.urlencode({"GROUP": g, "FORMAT": "tle"}), 60).decode(), grupo, vistos, tope)
        except Exception as e:
            print("  satélites", g, e)
        time.sleep(1)
    if len(sats) < 20:
        raise RuntimeError("CelesTrak devolvió muy pocos satélites")
    escribir("satelites.json", {"generado": iso(), "fuente": "CelesTrak", "sats": sats})
    return f"{len(sats)} satélites"


# --------------------------------------------------------------------------- aviones: interferencias GPS
PUNTOS_GPS = [(40, -4), (36, -5.5), (33, -7), (28, -15.5), (36.5, 3), (32, 13), (30, 31), (34.5, 33), (32, 35.5), (36, 38),
              (33, 44), (26, 51), (26, 56), (32, 52), (21, 39), (13, 44), (39, 33), (41, 29), (18.5, -70), (22, -80),
              (9, -66), (5, -74), (22, -100), (14, -87), (9, -80), (-10, -76), (-17, -65), (-34, -60), (-33, -71), (-1, -78)]


def interferencias():
    acum = leer("interferencias_acum.json", {"horas": {}})
    hora = AHORA.strftime("%Y-%m-%dT%H")
    celdas = {}
    vistos = set()
    for la, lo in PUNTOS_GPS:
        try:
            d = json.loads(bajar(f"https://api.adsb.lol/v2/lat/{la}/lon/{lo}/dist/250", 30))
        except Exception as e:
            print("  gps", la, lo, e)
            time.sleep(1.2)
            continue
        for a in d.get("ac", []):
            if a.get("hex") in vistos or a.get("lat") is None or a.get("nac_p") is None or a.get("alt_baro") == "ground":
                continue
            vistos.add(a["hex"])
            k = f"{int(a['lon'] // 1)},{int(a['lat'] // 1)}"
            c = celdas.setdefault(k, [0, 0])
            c[0] += 1
            if a["nac_p"] < 8:          # posición degradada (criterio de gpsjam.org)
                c[1] += 1
        time.sleep(1.2)
    if not vistos:
        raise RuntimeError("adsb.lol no devolvió aviones")
    acum["horas"][hora] = celdas
    corte = (AHORA - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H")
    acum["horas"] = {h: v for h, v in acum["horas"].items() if h > corte}
    escribir("interferencias_acum.json", acum)
    total = {}
    for v in acum["horas"].values():
        for k, (t, m) in v.items():
            c = total.setdefault(k, [0, 0])
            c[0] += t
            c[1] += m
    out = [[int(k.split(",")[0]), int(k.split(",")[1]), t, m] for k, (t, m) in total.items()]
    escribir("interferencias.json", {"generado": iso(), "horas": len(acum["horas"]), "paso": 1,
                                     "criterio": "NACp < 8", "fuente": "adsb.lol", "celdas": out})
    return f"{len(vistos)} aviones, {len(out)} celdas"


# --------------------------------------------------------------------------- buques (AIS)
CAJAS_AIS = [  # [[lat_min, lon_min], [lat_max, lon_max]]
    [[34.5, -10.5], [37.5, -1.0]],     # Estrecho de Gibraltar y Alborán
    [[35.0, -1.0], [44.0, 36.5]],      # Mediterráneo
    [[26.0, -19.0], [30.0, -12.5]],    # Canarias
    [[10.5, 32.0], [31.5, 44.0]],      # Suez y mar Rojo
    [[10.0, 43.0], [16.0, 52.0]],      # Bab el-Mandeb y golfo de Adén
    [[22.0, 47.0], [30.5, 60.0]],      # Golfo Pérsico y Ormuz
    [[7.0, -84.0], [10.5, -77.0]],     # Panamá
    [[10.0, -90.0], [23.5, -60.0]],    # Caribe
    [[18.0, -98.0], [30.5, -80.0]],    # Golfo de México
    [[-40.0, -60.0], [-33.0, -50.0]],  # Río de la Plata
    [[-20.0, -82.0], [5.0, -70.0]],    # Pacífico de Colombia, Ecuador y Perú
]


def buques():
    clave = os.environ.get("AISSTREAM_KEY", "").strip()
    if not clave:
        return "sin clave AISSTREAM_KEY: se salta"
    import asyncio
    try:
        import websockets
    except ImportError:
        return "falta el paquete websockets"
    estatico = leer("buques_estatico.json", {})
    pos = {}

    async def escuchar(segundos=240):
        async with websockets.connect("wss://stream.aisstream.io/v0/stream", open_timeout=30, max_size=2**22) as ws:
            await ws.send(json.dumps({"APIKey": clave, "BoundingBoxes": CAJAS_AIS,
                                      "FilterMessageTypes": ["PositionReport", "StandardClassBPositionReport", "ShipStaticData"]}))
            fin = time.time() + segundos
            while time.time() < fin:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                except asyncio.TimeoutError:
                    continue
                meta, tipo = m.get("MetaData", {}), m.get("MessageType")
                cuerpo = m.get("Message", {}).get(tipo, {})
                mmsi = str(meta.get("MMSI") or cuerpo.get("UserID") or "")
                if not mmsi:
                    continue
                if tipo == "ShipStaticData":
                    e = estatico.setdefault(mmsi, {})
                    e.update({"n": (cuerpo.get("Name") or "").strip(), "tipo": cuerpo.get("Type", 0),
                              "dest": (cuerpo.get("Destination") or "").strip(),
                              "largo": (cuerpo.get("Dimension") or {}).get("A", 0) + (cuerpo.get("Dimension") or {}).get("B", 0)})
                    continue
                la, lo = cuerpo.get("Latitude"), cuerpo.get("Longitude")
                if la is None or lo is None or abs(la) > 90 or abs(lo) > 180:
                    continue
                cog, hdg = cuerpo.get("Cog", 0), cuerpo.get("TrueHeading", 511)
                pos[mmsi] = {"mmsi": mmsi, "lat": round(la, 5), "lon": round(lo, 5), "sog": round(cuerpo.get("Sog", 0), 1),
                             "cog": round(cog if cog < 360 else (hdg if hdg < 360 else 0), 1),
                             "hdg": hdg if hdg < 360 else None, "t": int(time.time() * 1000),
                             "n": (meta.get("ShipName") or "").strip()}

    try:
        asyncio.run(escuchar())
    except Exception as e:
        print("  ais", e)
    if not pos:
        raise RuntimeError("aisstream no envió posiciones")
    items = []
    for mmsi, p in pos.items():
        e = estatico.get(mmsi, {})
        p["n"] = e.get("n") or p["n"]
        p["tipo"] = e.get("tipo", 0)
        if e.get("dest"):
            p["dest"] = e["dest"]
        if e.get("largo"):
            p["largo"] = e["largo"]
        items.append(p)
    items.sort(key=lambda x: (tipo_prioridad(x["tipo"]), -x["sog"]))
    items = items[:8000]
    if len(estatico) > 60000:
        estatico = dict(list(estatico.items())[-40000:])
    escribir("buques_estatico.json", estatico)
    escribir("buques.json", {"generado": iso(), "fuente": "aisstream.io", "items": items})
    return f"{len(items)} buques"


def tipo_prioridad(t):
    t = int(t or 0)
    return 0 if t in (35, 55) else 1 if 80 <= t <= 89 else 2 if 70 <= t <= 79 else 3


# --------------------------------------------------------------------------- ciclones (GDACS)
def ciclones():
    d = json.loads(bajar("https://www.gdacs.org/gdacsapi/api/events/geteventlist/MAP?eventlist=TC", 60))
    items = []
    for f in d.get("features", []):
        p = f.get("properties", {})
        g = f.get("geometry", {})
        if g.get("type") != "Point" or str(p.get("iscurrent", "true")).lower() == "false":
            continue
        sev = p.get("severitydata") or {}
        viento = sev.get("severity")
        items.append({"id": str(p.get("eventid")), "n": p.get("eventname") or p.get("name") or "Ciclón",
                      "nivel": p.get("alertlevel"), "lon": g["coordinates"][0], "lat": g["coordinates"][1],
                      "viento": round(viento) if isinstance(viento, (int, float)) and sev.get("severityunit") == "km/h" else None,
                      "des": html.unescape(re.sub("<[^>]+>", "", p.get("description") or p.get("htmldescription") or ""))[:300],
                      "url": (p.get("url") or {}).get("report") or "https://www.gdacs.org"})
    escribir("ciclones.json", {"generado": iso(), "fuente": "GDACS", "items": items})
    return f"{len(items)} ciclones"


# --------------------------------------------------------------------------- portaaviones (USNI News)
ZONAS_MAR = {  # texto en inglés (minúsculas) -> (nombre en español, lat, lon)
    "arabian sea": ("Mar Arábigo", 16.0, 62.5), "gulf of oman": ("Golfo de Omán", 24.5, 58.5),
    "persian gulf": ("Golfo Pérsico", 27.0, 51.5), "arabian gulf": ("Golfo Pérsico", 27.0, 51.5),
    "red sea": ("Mar Rojo", 20.0, 38.8), "gulf of aden": ("Golfo de Adén", 12.6, 47.5),
    "eastern mediterranean": ("Mediterráneo oriental", 34.0, 31.0), "western mediterranean": ("Mediterráneo occidental", 38.5, 4.5),
    "central mediterranean": ("Mediterráneo central", 36.0, 17.0), "mediterranean": ("Mediterráneo", 36.0, 18.0),
    "adriatic": ("Adriático", 42.5, 16.0), "aegean": ("Egeo", 38.5, 25.0), "ionian sea": ("Jónico", 38.0, 19.0),
    "north sea": ("Mar del Norte", 56.0, 3.0), "norwegian sea": ("Mar de Noruega", 67.0, 5.0), "baltic": ("Báltico", 56.5, 18.5),
    "north atlantic": ("Atlántico norte", 40.0, -40.0), "eastern atlantic": ("Atlántico oriental", 38.0, -15.0),
    "western atlantic": ("Atlántico occidental", 35.0, -70.0), "atlantic": ("Atlántico", 35.0, -45.0),
    "caribbean": ("Caribe", 15.0, -72.0), "gulf of mexico": ("Golfo de México", 25.0, -90.0),
    "eastern pacific": ("Pacífico oriental", 20.0, -120.0), "philippine sea": ("Mar de Filipinas", 20.0, 132.0),
    "south china sea": ("Mar de China Meridional", 13.0, 115.0), "east china sea": ("Mar de China Oriental", 29.0, 125.0),
    "sea of japan": ("Mar de Japón", 39.0, 134.0), "western pacific": ("Pacífico occidental", 15.0, 140.0),
    "pacific": ("Pacífico", 20.0, -150.0), "indian ocean": ("Océano Índico", 0.0, 80.0), "bay of bengal": ("Golfo de Bengala", 14.0, 88.0),
    "yokosuka": ("En puerto en Yokosuka (Japón)", 35.29, 139.67), "sasebo": ("En puerto en Sasebo (Japón)", 33.15, 129.7),
    "singapore": ("En puerto en Singapur", 1.25, 103.85), "guam": ("Guam", 13.44, 144.65), "pearl harbor": ("Pearl Harbor (Hawái)", 21.35, -157.95),
    "san diego": ("En puerto en San Diego", 32.68, -117.12), "norfolk": ("En puerto en Norfolk", 36.95, -76.33),
    "bremerton": ("En puerto en Bremerton", 47.56, -122.63), "everett": ("En puerto en Everett", 47.99, -122.22),
    "mayport": ("En puerto en Mayport", 30.39, -81.4), "rota": ("En puerto en Rota (España)", 36.62, -6.33),
    "souda bay": ("Bahía de Souda (Creta)", 35.49, 24.08), "split": ("En puerto en Split (Croacia)", 43.5, 16.44),
    "dubai": ("En puerto en Dubái", 25.27, 55.28), "bahrain": ("Bahréin", 26.21, 50.61), "duqm": ("En puerto en Duqm (Omán)", 19.66, 57.7),
}
RE_BUQUE = re.compile(r"USS ([A-Z][A-Za-z\.\s]{2,30}?) \((CVN|LHA|LHD)-(\d{1,2})\)")


def portaaviones():
    if not toca("portaaviones.json", 12):
        return "al día"
    rss = bajar("https://news.usni.org/category/fleet-tracker/feed", 60).decode("utf-8", "replace")
    item = re.search(r"<item>(.*?)</item>", rss, re.S)
    if not item:
        raise RuntimeError("feed de USNI sin artículos")
    it = item.group(1)
    enlace = re.search(r"<link>(.*?)</link>", it).group(1).strip()
    titulo = html.unescape(re.search(r"<title>(.*?)</title>", it, re.S).group(1))
    cuerpo = re.search(r"<content:encoded><!\[CDATA\[(.*?)\]\]></content:encoded>", it, re.S)
    texto = cuerpo.group(1) if cuerpo else bajar(enlace, 60).decode("utf-8", "replace")
    # trocea por encabezados: "In the Arabian Sea", "In Yokosuka, Japan", "In the Western Atlantic"…
    partes = re.split(r"<h[2-4][^>]*>(.*?)</h[2-4]>", texto, flags=re.S)
    items, vistos = [], set()
    zona_actual = None
    for i, trozo in enumerate(partes):
        if i % 2 == 1:
            zona_actual = html.unescape(re.sub("<[^>]+>", "", trozo)).strip()
            continue
        if not zona_actual:
            continue
        z = zona_actual.lower()
        clave = next((k for k in sorted(ZONAS_MAR, key=len, reverse=True) if k in z), None)
        if not clave:
            continue
        nombre_es, la, lo = ZONAS_MAR[clave]
        plano = html.unescape(re.sub("<[^>]+>", " ", trozo))
        for m in RE_BUQUE.finditer(plano):
            casco = f"{m.group(2)}-{m.group(3)}"
            if casco in vistos:
                continue
            vistos.add(casco)
            n_misma = sum(1 for x in items if x["zona"] == zona_actual)
            items.append({"n": "USS " + " ".join(m.group(1).split()), "casco": casco,
                          "tipo": "portaaviones" if m.group(2) == "CVN" else "anfibio",
                          "zona": zona_actual, "zona_es": nombre_es,
                          "lat": round(la + 0.9 * n_misma, 2), "lon": round(lo + 1.1 * n_misma, 2), "r": 0})
    if not items:
        raise RuntimeError("no se reconoció ningún buque en el artículo de USNI")
    fecha = re.search(r"([A-Z][a-z]+)\.? (\d{1,2}), (\d{4})", titulo)
    MESES = {"jan": "enero", "feb": "febrero", "mar": "marzo", "apr": "abril", "may": "mayo", "jun": "junio", "jul": "julio",
             "aug": "agosto", "sep": "septiembre", "oct": "octubre", "nov": "noviembre", "dec": "diciembre"}
    escribir("portaaviones.json", {"generado": iso(), "fuente": "USNI News", "fuente_url": enlace,
                                   "titulo": titulo, "fecha_txt": f"{fecha.group(2)} de {MESES.get(fecha.group(1)[:3].lower(), fecha.group(1))} de {fecha.group(3)}" if fecha else "", "items": items})
    return f"{len(items)} buques ({titulo})"


# --------------------------------------------------------------------------- OpenStreetMap (Overpass)
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
CAJAS_OSM = [(-56, -118, 33, -34), (19, -19, 44.5, 12), (10, 25, 42, 63)]  # sur, oeste, norte, este


def overpass(q):
    ultimo = None
    for url in OVERPASS:
        try:
            return json.loads(bajar(url, 300, datos=urllib.parse.urlencode({"data": q}).encode()))
        except Exception as e:
            ultimo = e
            time.sleep(10)
    raise ultimo


def instalaciones():
    if not toca("instalaciones.json", 24 * 7):
        return "al día"
    items, vistos = [], set()
    for s, o, n, e in CAJAS_OSM:
        b = f"({s},{o},{n},{e})"
        q = f"""[out:json][timeout:240];
(
  nwr["military"~"^(base|airfield|naval_base)$"]["name"]{b};
  nwr["landuse"="military"]["military"~"^(base|airfield|naval_base)$"]["name"]{b};
  nwr["power"="plant"]["plant:source"="nuclear"]{b};
  nwr["industrial"="nuclear"]["name"]{b};
);
out center tags;"""
        d = overpass(q)
        for el in d.get("elements", []):
            t = el.get("tags", {})
            la = el.get("lat") or (el.get("center") or {}).get("lat")
            lo = el.get("lon") or (el.get("center") or {}).get("lon")
            if la is None:
                continue
            nuclear = t.get("plant:source") == "nuclear" or t.get("industrial") == "nuclear"
            tipo = "nuclear" if nuclear else {"airfield": "aerea", "naval_base": "naval"}.get(t.get("military"), "base")
            nombre = t.get("name:es") or t.get("name") or ("Central nuclear" if nuclear else "Instalación militar")
            clave = (tipo, nombre.lower(), round(la, 1), round(lo, 1))
            if clave in vistos:
                continue
            vistos.add(clave)
            sub = ""
            if nuclear:
                sub = "Central" if t.get("power") == "plant" else "Instalación nuclear"
                if t.get("plant:output:electricity"):
                    sub += f" · {t['plant:output:electricity']}"
            items.append({"id": f"{el['type'][0]}{el['id']}", "tipo": tipo, "sub": sub, "n": nombre,
                          "pais": t.get("addr:country", ""), "op": t.get("operator", ""), "nota": t.get("description", "")[:200],
                          "lat": round(la, 5), "lon": round(lo, 5), "imp": 3 if nuclear else 2 if t.get("military") in ("airfield", "naval_base") else 1,
                          "osm": f"https://www.openstreetmap.org/{el['type']}/{el['id']}"})
        time.sleep(20)
    if len(items) < 10:
        raise RuntimeError("Overpass devolvió muy pocas instalaciones")
    escribir("instalaciones.json", {"generado": iso(), "fuente": "OpenStreetMap", "licencia": "ODbL", "items": items})
    return f"{len(items)} instalaciones"


FRENTES_Q = [
    ("Muro del Sáhara Occidental (berma)", "Muro defensivo", (20.7, -17.2, 28.8, -8.6),
     'way["name"~"berm|muro|wall|mur |جدار",i]', "Muro de arena y minas de unos 2.700 km levantado por Marruecos en los años 80; separa la zona que controla de la que controla el Frente Polisario."),
]


def frentes():
    if not toca("frentes.json", 24 * 7):
        return "al día"
    items = []
    for nombre, tipo, (s, o, n, e), filtro, nota in FRENTES_Q:
        d = overpass(f"[out:json][timeout:180];{filtro}({s},{o},{n},{e});out geom;")
        lineas = [[[p["lon"], p["lat"]] for p in el.get("geometry", [])] for el in d.get("elements", []) if el.get("geometry")]
        lineas = [l for l in lineas if len(l) > 1]
        if lineas:
            items.append({"n": nombre, "tipo": tipo, "nota": nota, "geom": {"type": "MultiLineString", "coordinates": lineas},
                          "url": "https://www.openstreetmap.org"})
        time.sleep(15)
    escribir("frentes.json", {"generado": iso(), "fuente": "OpenStreetMap", "licencia": "ODbL", "items": items})
    return f"{len(items)} líneas"


def main():
    tareas = [("satélites", satelites), ("interferencias GPS", interferencias), ("buques", buques), ("ciclones", ciclones),
              ("portaaviones", portaaviones), ("instalaciones", instalaciones), ("frentes", frentes)]
    solo = set(sys.argv[1:])
    for nombre, fn in tareas:
        if solo and fn.__name__ not in solo:
            continue
        t0 = time.time()
        try:
            print(f"{nombre}: {fn()} ({time.time() - t0:.0f} s)")
        except Exception as e:
            print(f"{nombre}: FALLO, se conserva el fichero anterior ({e})")


if __name__ == "__main__":
    main()
