#!/usr/bin/env python3
"""
Motor automático del mapa de seguridad (Hispanidad y zonas clave).

Cada vez que se ejecuta:
  1. Descarga de GDELT 2.0 los paquetes de sucesos de cada 15 minutos que aún no ha leído
     (prensa en inglés y prensa traducida de otros idiomas, incluido el español).
  2. Se queda solo con sucesos de seguridad (ataques, bombardeos, atentados, secuestros,
     despliegues militares, detenciones, disturbios) situados en los países y estrechos vigilados.
  3. Junta en un solo suceso las noticias sobre el mismo hecho (mismo tipo, mismo lugar, mismo día)
     y cuenta cuántos medios distintos lo cuentan -> confianza alta / media / baja.
  4. Intenta leer el titular de la noticia original para mostrarlo.
  5. Escribe datos/eventos.json (lo que lee el mapa) y datos/estado.json (memoria del motor).

Solo usa la biblioteca estándar de Python. No necesita claves ni cuentas.
"""
import csv, io, json, os, re, sys, zipfile, html, datetime as dt
import urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor

BASE = os.environ.get("GDELT_BASE", "http://data.gdeltproject.org/gdeltv2")
SALIDA = os.environ.get("SALIDA", "datos")
DIAS = int(os.environ.get("DIAS", "90"))   # días que se guardan; lo más antiguo se borra solo
RELLENO_H = int(os.environ.get("RELLENO_HORAS", "72"))  # en la primera ejecución, horas hacia atrás
MAX_TITULARES = int(os.environ.get("MAX_TITULARES", "250"))
UA = "Mozilla/5.0 (compatible; mapa-seguridad-hispanidad/1.0)"

csv.field_size_limit(10**7)

# ---------- Países vigilados (códigos FIPS que usa GDELT) ----------
REGIONES = {
    "hispanoamerica": {"MX": "México", "GT": "Guatemala", "HO": "Honduras", "ES": "El Salvador",
        "NU": "Nicaragua", "CS": "Costa Rica", "PM": "Panamá", "CU": "Cuba", "DR": "República Dominicana",
        "RQ": "Puerto Rico", "CO": "Colombia", "VE": "Venezuela", "EC": "Ecuador", "PE": "Perú",
        "BL": "Bolivia", "CI": "Chile", "AR": "Argentina", "UY": "Uruguay", "PA": "Paraguay"},
    "espana": {"SP": "España", "GI": "Gibraltar"},
    "magreb": {"MO": "Marruecos", "WI": "Sáhara Occidental", "AG": "Argelia", "EK": "Guinea Ecuatorial"},
    "oriente": {"IS": "Israel", "WE": "Cisjordania", "GZ": "Gaza", "LE": "Líbano", "SY": "Siria",
        "JO": "Jordania", "IZ": "Irak", "IR": "Irán", "SA": "Arabia Saudí", "YM": "Yemen", "MU": "Omán",
        "AE": "Emiratos Árabes Unidos", "QA": "Catar", "BA": "Baréin", "KU": "Kuwait", "TU": "Turquía",
        "EG": "Egipto"},
    "lusofonia": {"PO": "Portugal", "BR": "Brasil"},
    "filipinas": {"RP": "Filipinas"},
}
PAIS = {c: (r, n) for r, d in REGIONES.items() for c, n in d.items()}

# Países hispanos (y hermanos) que actúan FUERA de su territorio: tropas, policía o espías en otro país.
# Códigos de país de los actores en GDELT (CAMEO, tres letras).
ACTOR_HISP = {"ESP": "España", "MEX": "México", "GTM": "Guatemala", "HND": "Honduras", "SLV": "El Salvador", "NIC": "Nicaragua",
    "CRI": "Costa Rica", "PAN": "Panamá", "CUB": "Cuba", "DOM": "República Dominicana", "COL": "Colombia", "VEN": "Venezuela",
    "ECU": "Ecuador", "PER": "Perú", "BOL": "Bolivia", "CHL": "Chile", "ARG": "Argentina", "URY": "Uruguay", "PRY": "Paraguay",
    "GNQ": "Guinea Ecuatorial", "PRT": "Portugal", "BRA": "Brasil", "PHL": "Filipinas"}
TIPO_FUERZA = {"MIL", "COP", "SPY", "REB", "SEP"}
PAIS_ES = {"Haiti": "Haití", "Lebanon": "Líbano", "Ukraine": "Ucrania", "Russia": "Rusia", "Sudan": "Sudán", "Latvia": "Letonia",
    "Mali": "Malí", "United States": "Estados Unidos", "Somalia": "Somalia", "Iraq": "Irak", "Afghanistan": "Afganistán",
    "Central African Republic": "República Centroafricana", "Mozambique": "Mozambique", "Libya": "Libia", "Turkey": "Turquía",
    "Jamaica": "Jamaica", "Trinidad and Tobago": "Trinidad y Tobago", "Guyana": "Guyana", "Belize": "Belice", "France": "Francia",
    "Italy": "Italia", "Netherlands": "Países Bajos", "Belgium": "Bélgica", "Romania": "Rumanía", "Lithuania": "Lituania",
    "Estonia": "Estonia", "Poland": "Polonia", "Slovakia": "Eslovaquia", "Bosnia and Herzegovina": "Bosnia", "Kosovo": "Kosovo",
    "Democratic Republic of the Congo": "R. D. del Congo", "South Sudan": "Sudán del Sur", "Cyprus": "Chipre", "Djibouti": "Yibuti"}

# Estrechos: caja [lat_min, lat_max, lon_min, lon_max]
ESTRECHOS = {
    "gibraltar": ("Estrecho de Gibraltar", (35.6, 36.4, -6.4, -4.9)),
    "ormuz": ("Estrecho de Ormuz", (25.3, 27.4, 55.3, 57.8)),
    "bab": ("Bab el-Mandeb", (11.3, 14.0, 42.2, 44.4)),
    "suez": ("Canal de Suez", (29.7, 31.5, 32.0, 32.8)),
    "panama": ("Canal de Panamá", (8.7, 9.5, -80.1, -79.3)),
}

# ---------- Tipos de suceso (códigos CAMEO de GDELT) ----------
def categoria(code, actores, url):
    t = (actores + " " + url).lower()
    if code[:3] == "181":
        return "secuestro"
    if code[:3] in ("183", "185", "186"):
        return "atentado"
    if re.search(r"narco|cartel|c%c3%a1rtel|cártel|drug|droga|cocain|coca%c3%adna|hach|trafficking|sicari|clan-del-golfo|tren-de-aragua", t):
        if code[:2] in ("17", "18", "19", "20", "15") or code[:3] in ("145",):
            return "narco"
    if code[:3] in ("195",) or code[:3] == "194" or code[:4] in ("1831", "1832", "1833") and "drone" in t:
        return "drones"
    if re.search(r"ship|vessel|tanker|buque|barco|petrolero|naval|maritim|mar%c3%adtim|navire", t) and code[:2] in ("18", "19", "20", "15"):
        return "maritimo"
    if code[:3] in ("183", "185", "186"):
        return "atentado"
    if code[:2] in ("18", "19", "20"):
        return "armado"
    if code[:2] == "15" or code == "138":
        return "militar"
    if code in ("173", "1711", "1712", "174"):
        return "detencion"
    if code[:3] == "145":
        return "disturbios"
    return None

def gravedad(code, goldstein):
    if code[:2] == "20" or goldstein <= -9.5: return 3
    if code[:2] in ("18", "19") or goldstein <= -7: return 2
    return 1

RUIDO = re.compile(r"/(deportes?|sports?|futbol|football|soccer|liga|nba|nfl|mlb|horoscopo|entretenimiento|espectaculos|"
                   r"celebrit|cine|movies?|music|musica|series|tv-shows|gaming|videojuegos|recetas|lifestyle)/", re.I)

def dominio(url):
    try:
        h = urllib.parse.urlparse(url).hostname or ""
        h = h.lower()
        return h[4:] if h.startswith("www.") else h
    except Exception:
        return ""

def zona_de(lat, lon):
    for z, (_, (a, b, c, d)) in ESTRECHOS.items():
        if a <= lat <= b and c <= lon <= d:
            return z
    return None

# ---------- Descarga ----------
def bajar(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def filas_zip(url):
    try:
        data = bajar(url)
    except Exception as e:
        print("  aviso: no se pudo bajar", url, e, file=sys.stderr)
        return None
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        nombre = z.namelist()[0]
        texto = z.read(nombre).decode("utf-8", "replace")
    return list(csv.reader(io.StringIO(texto), delimiter="\t"))

def franjas(desde, hasta):
    t = desde
    while t <= hasta:
        yield t.strftime("%Y%m%d%H%M%S")
        t += dt.timedelta(minutes=15)

def ultima_franja():
    try:
        txt = bajar(f"{BASE}/lastupdate.txt", 30).decode()
        m = re.search(r"/(\d{14})\.export", txt)
        if m:
            return dt.datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    except Exception as e:
        print("  aviso: lastupdate.txt", e, file=sys.stderr)
    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(minutes=20)
    return ahora.replace(minute=ahora.minute // 15 * 15, second=0, microsecond=0)

# ---------- Lectura de filas GDELT 2.0 (61 columnas) ----------
def procesar_fila(f):
    if len(f) < 61 or f[25] != "1":           # solo el suceso principal de cada noticia
        return None
    code = f[26]
    try:
        geotipo = int(f[51] or 0)
        lat, lon = float(f[56]), float(f[57])
        gold = float(f[30] or 0)
        nsrc = int(f[32] or 0)
    except ValueError:
        return None
    if geotipo < 2:                          # descarta "punto en el centro del país": demasiado impreciso
        return None
    url = f[60]
    if RUIDO.search(url):
        return None
    zona = zona_de(lat, lon)
    con = None
    pais_cod = f[53]
    if pais_cod in PAIS:
        region, pais = PAIS[pais_cod]
    elif zona:
        region, pais = {"ormuz": "oriente", "bab": "oriente", "suez": "oriente", "panama": "hispanoamerica"}.get(zona, "espana"), ""
    else:
        # ¿un país hispano actúa fuera de su territorio? (p. ej. soldados salvadoreños en Haití)
        for cc, tipo in ((f[7], f[12]), (f[17], f[22])):
            if cc in ACTOR_HISP and tipo in TIPO_FUERZA:
                con = ACTOR_HISP[cc]
                break
        if not con or code[:2] not in ("15", "17", "18", "19", "20"):
            return None
        region = "exterior"
        nombre = (f[52] or "").split(",")[-1].strip()
        pais = PAIS_ES.get(nombre, nombre)
    actores = " ".join([f[6], f[16], f[12], f[22]])
    if "CRM" in (f[12], f[13], f[22], f[23]):
        actores += " cartel"
    cat = categoria(code, actores, url)
    if code[:3] == "191" and (zona or re.search(r"strait|estrecho|ship|buque|vessel|tanker|petroler|naval", url.lower())):
        cat = "bloqueo"    # bloqueo o cierre de un paso marítimo
    if not cat:
        return None
    return {
        "cat": cat, "region": region, "pais": pais, "lugar": f[52].split(",")[0].strip() if f[52] else pais,
        "lugar_completo": f[52], "lat": round(lat, 3), "lon": round(lon, 3),
        "prec": "región" if geotipo in (2, 5) else "ciudad", "feature": f[58] or f"{lat:.1f},{lon:.1f}",
        "fecha": f"{f[59][:4]}-{f[59][4:6]}-{f[59][6:8]}", "code": code, "grav": gravedad(code, gold),
        "nsrc": nsrc, "url": url, "zona": zona,
        "actores": [a for a in (f[6], f[16]) if a], **({"con": con} if con else {}),
    }

# Grupos criminales y armados que se reconocen en los nombres de actores, titulares y enlaces
GRUPOS = [
    ("CJNG", r"cjng|jalisco nueva generaci|jalisco new generation|jalisco-nueva-generacion|el mencho"),
    ("Cártel de Sinaloa", r"c[aá]rtel de sinaloa|sinaloa cartel|cartel-de-sinaloa|chapitos|mayiza|los mayos|el mayo"),
    ("Cártel del Golfo", r"c[aá]rtel del golfo|gulf cartel|cartel-del-golfo"),
    ("Cártel del Noreste", r"c[aá]rtel del noreste|cartel-del-noreste|northeast cartel"),
    ("Familia Michoacana", r"familia michoacana|familia-michoacana"),
    ("Clan del Golfo / EGC", r"clan del golfo|clan-del-golfo|ej[eé]rcito gaitanista|\begc\b|gaitanista|\bagc\b"),
    ("ELN", r"\beln\b|ej[eé]rcito de liberaci[oó]n nacional|national liberation army"),
    ("Disidencias de las FARC", r"disidencias?|\bfarc\b|mordisco|calarc[aá]|segunda marquetalia|estado mayor central|frente 33"),
    ("Tren de Aragua", r"tren de aragua|tren-de-aragua"),
    ("Los Lobos", r"los lobos(?! de)|los-lobos"),
    ("Los Choneros", r"choneros"),
    ("MS-13", r"\bms-?13\b|mara salvatrucha"),
    ("Barrio 18", r"barrio 18|barrio-18|pandilla 18"),
    ("Cartel del Diablo", r"cartel del diablo|cartel-del-diablo"),
    ("Cárteles Unidos", r"c[aá]rteles unidos|carteles-unidos"),
    ("PCC", r"primer comando|primeiro comando|\bpcc\b"),
    ("Comando Vermelho", r"comando vermelho|comando-vermelho"),
    ("EPP", r"ej[eé]rcito del pueblo paraguayo|\bepp\b"),
    ("Sendero Luminoso", r"sendero luminoso|\bvraem\b|mpcp"),
    ("Los Monos", r"los monos|los-monos"),
    ("Los Menores", r"los menores(?= de rosario|,| banda)|banda-los-menores"),
    ("Los Pulpos", r"los pulpos|los-pulpos"),
    ("Los Huistas", r"huistas"),
    ("Los Tiguerones", r"tiguerones"),
    ("Los Lorenzana", r"lorenzanas?\b"),
    ("Los Mendoza", r"los mendoza\b"),
    ("Los Chamalé", r"chamal[eé]|los ponchos"),
    ("Clan Montes Bobadilla", r"montes bobadilla"),
    ("Bagdad", r"pandilla bagdad|\bbagdad\b(?=.*panam)"),
    ("Calor Calor", r"calor[ -]calor"),
    ("Los Costeños", r"los coste[nñ]os"),
    ("Los Pepes", r"los pepes\b"),
    ("Los Shottas", r"shottas"),
    ("Tren del Llano", r"tren del llano"),
    ("Los Lagartos", r"los lagartos(?=.*ecuador|.*guayaquil|.*el oro)"),
    ("Comandos de la Frontera", r"comandos de (la )?frontera|\bcneb\b"),
    ("Terceiro Comando Puro", r"terceiro comando puro|\btcp\b(?=.*(rio|rj|favela|comando))"),
    ("Guardiões do Estado", r"guardi[oõ]es do estado|\bgde\b(?=.*(cear|fortaleza))"),
    ("NPA", r"new people.?s army|\bnpa\b|nuevo ej[eé]rcito del pueblo|communist terrorist group|\bcpp-npa\b"),
    ("Dawlah Islamiyah", r"dawlah islamiy|maute|hassan group|\bdi-?mg\b|\bdi-?hg\b"),
    ("BIFF", r"\bbiff\b|bangsamoro islamic freedom"),
    ("Abu Sayyaf", r"abu sayyaf"),
]

def grupos_de(texto):
    t = texto.lower()
    return [g for g, rx in GRUPOS if re.search(rx, t)]

CAT_TXT = {"secuestro": "Secuestro", "bloqueo": "Bloqueo de paso marítimo", "armado": "Ataque armado", "drones": "Bombardeo o ataque con drones/misiles", "atentado": "Atentado o asesinato",
           "narco": "Suceso de narcotráfico o crimen organizado", "maritimo": "Incidente marítimo",
           "militar": "Movimiento o amenaza militar", "detencion": "Operativo o detención", "disturbios": "Disturbios"}

# ---------- Titulares ----------
def _meta(crudo, *props):
    for pr in props:
        for pat in (r'<meta[^>]+(?:property|name)=["\']%s["\'][^>]*content=["\']([^"\']+)' % re.escape(pr),
                    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']%s["\']' % re.escape(pr)):
            m = re.search(pat, crudo, re.I)
            if m:
                return html.unescape(m.group(1)).strip()
    return None

def titular(url):
    """Lee la cabecera de la noticia: titular, imagen de portada, entradilla y vídeo (si los publica el medio)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "es,en;q=0.8"})
        with urllib.request.urlopen(req, timeout=8) as r:
            crudo = r.read(300_000).decode("utf-8", "replace")
    except Exception:
        return None
    info = {}
    t = _meta(crudo, "og:title", "twitter:title")
    if not t:
        m = re.search(r"<title[^>]*>(.*?)</title>", crudo, re.I | re.S)
        t = html.unescape(m.group(1)).strip() if m else None
    if t:
        t = re.sub(r"\s+", " ", t)
        t = re.split(r"\s[|·–—-]\s(?=[^|·–—-]{2,40}$)", t)[0].strip()   # quita " | Nombre del medio"
        if 15 <= len(t) <= 220:
            info["t"] = t
    img = _meta(crudo, "og:image:secure_url", "og:image", "twitter:image")
    if img and img.startswith("//"):
        img = "https:" + img
    if img and img.startswith("https://") and not re.search(r"logo|favicon|default|placeholder", img, re.I):
        info["img"] = img
    d = _meta(crudo, "og:description", "description", "twitter:description")
    if d:
        d = re.sub(r"\s+", " ", d).strip()
        if len(d) >= 40:
            info["desc"] = d if len(d) <= 240 else d[:237].rsplit(" ", 1)[0] + "…"
    yt = re.search(r"(?:youtube\.com/embed/|youtube-nocookie\.com/embed/|youtu\.be/)([A-Za-z0-9_-]{11})", crudo)
    if yt:
        info["yt"] = yt.group(1)
    else:
        v = _meta(crudo, "og:video:secure_url", "og:video:url", "og:video")
        if v and v.startswith("https://"):
            info["vid"] = v
    return info or None

def _info(x):
    """Compatibilidad: antes solo se guardaba el titular como texto."""
    if isinstance(x, str):
        return {"t": x} if x else {}
    return x or {}

# ---------- Incendios (NASA FIRMS, archivos públicos sin clave) ----------
FIRMS = os.environ.get("FIRMS_BASE", "https://firms.modaps.eosdis.nasa.gov/data/active_fire")
FIRMS_ARCHIVOS = ["noaa-20-viirs-c2/csv/J1_VIIRS_C2_Global_24h.csv", "suomi-npp-viirs-c2/csv/SUOMI_VIIRS_C2_Global_24h.csv"]
# Cajas aproximadas [lat_min, lat_max, lon_min, lon_max] -> país
CAJAS = [
    ("México", 14.5, 32.8, -118.5, -86.7), ("Guatemala", 13.7, 17.9, -92.3, -88.2), ("Honduras", 12.9, 16.5, -89.4, -83.1),
    ("El Salvador", 13.1, 14.5, -90.2, -87.6), ("Nicaragua", 10.7, 15.1, -87.7, -82.7), ("Costa Rica", 8.0, 11.3, -86.0, -82.5),
    ("Panamá", 7.2, 9.7, -83.1, -77.1), ("Cuba", 19.8, 23.3, -85.0, -74.1), ("República Dominicana", 17.5, 20.0, -72.0, -68.3),
    ("Puerto Rico", 17.9, 18.6, -67.3, -65.2), ("Colombia", -4.3, 12.5, -79.1, -66.8), ("Venezuela", 0.6, 12.3, -73.4, -59.8),
    ("Ecuador", -5.0, 1.5, -81.1, -75.2), ("Perú", -18.4, -0.0, -81.4, -68.6), ("Bolivia", -22.9, -9.6, -69.7, -57.4),
    ("Paraguay", -27.6, -19.3, -62.7, -54.2), ("Chile", -56.0, -17.5, -75.8, -66.9), ("Argentina", -55.1, -21.8, -73.6, -53.6),
    ("Uruguay", -35.0, -30.1, -58.5, -53.1), ("España", 35.9, 43.8, -9.4, 4.4), ("España (Canarias)", 27.6, 29.5, -18.2, -13.3),
    ("Guinea Ecuatorial", 0.9, 3.8, 8.4, 11.4), ("Marruecos / Sáhara", 20.7, 35.9, -17.1, -1.0),
    ("Oriente Medio", 12.0, 38.0, 32.0, 63.0),
]
ORIENTE = {"Israel", "Palestina", "Líbano", "Siria", "Jordania", "Irak", "Irán", "Arabia Saudí", "Yemen", "Omán",
           "Emiratos Árabes Unidos", "Catar", "Baréin", "Kuwait", "Turquía", "Egipto"}
_PAISES = None
def _anillos(geom):
    if geom["type"] == "Polygon":
        return [geom["coordinates"]]
    return geom["coordinates"]
def _dentro(lat, lon, poligono):
    dentro = False
    for k, anillo in enumerate(poligono):
        j = len(anillo) - 1
        for i in range(len(anillo)):
            xi, yi = anillo[i]; xj, yj = anillo[j]
            if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
                dentro = not dentro
            j = i
    return dentro
def pais_por_caja(lat, lon):
    """País por fronteras reales (Natural Earth); si no cae en ninguno, por caja aproximada."""
    global _PAISES
    if _PAISES is None:
        g = json.load(open(os.path.join(os.path.dirname(__file__), "paises.json"), encoding="utf-8"))
        _PAISES = []
        for f in g["features"]:
            pols = _anillos(f["geometry"])
            xs = [p[0] for pol in pols for p in pol[0]]; ys = [p[1] for pol in pols for p in pol[0]]
            _PAISES.append((f["properties"]["n"], min(ys), max(ys), min(xs), max(xs), pols))
    for n, a, b, c, d, pols in _PAISES:
        if a <= lat <= b and c <= lon <= d and any(_dentro(lat, lon, pol) for pol in pols):
            return n
    for n, a, b, c, d in CAJAS:
        if a <= lat <= b and c <= lon <= d and n in ("España (Canarias)",):
            return "España"
    return None

def incendios(estado, hoy):
    """Junta los focos de calor cercanos en incendios y guarda su historia 7 días."""
    focos = []
    for arch in FIRMS_ARCHIVOS:
        try:
            texto = bajar(f"{FIRMS}/{arch}", 120).decode("utf-8", "replace")
        except Exception as e:
            print("  aviso: FIRMS", arch, e, file=sys.stderr)
            continue
        for f in csv.DictReader(io.StringIO(texto)):
            try:
                lat, lon = float(f["latitude"]), float(f["longitude"])
            except (KeyError, ValueError):
                continue
            if f.get("confidence", "n").lower().startswith("l"):
                continue      # descarta detecciones de baja confianza
            pais = pais_por_caja(lat, lon)
            if pais:
                focos.append((lat, lon, pais, f.get("acq_date", hoy), float(f.get("frp") or 0)))
    # agrupación por celdas de ~5 km unidas por vecindad
    celdas = {}
    for fo in focos:
        celdas.setdefault((round(fo[0] / 0.05), round(fo[1] / 0.05)), []).append(fo)
    vistos, grupos = set(), []
    for c in celdas:
        if c in vistos:
            continue
        pila, g = [c], []
        vistos.add(c)
        while pila:
            x = pila.pop(); g += celdas[x]
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    v = (x[0] + dx, x[1] + dy)
                    if v in celdas and v not in vistos:
                        vistos.add(v); pila.append(v)
        if len(g) >= 3:
            grupos.append(g)
    hist = estado.setdefault("incendios", {})
    for g in grupos:
        lat = sum(x[0] for x in g) / len(g); lon = sum(x[1] for x in g) / len(g)
        k = f"{round(lat, 1)},{round(lon, 1)}"
        h = hist.get(k) or {"inicio": min(x[3] for x in g), "lat": lat, "lon": lon, "pais": g[0][2], "max": 0}
        h.update({"ultimo": hoy, "lat": lat, "lon": lon, "focos": len(g), "frp": round(sum(x[4] for x in g)),
                  "max": max(h.get("max", 0), len(g))})
        hist[k] = h
    corte = (dt.datetime.strptime(hoy, "%Y-%m-%d") - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    for k in [k for k, h in hist.items() if h["ultimo"] < corte]:
        del hist[k]
    salida = []
    for k, h in hist.items():
        activo = h["ultimo"] >= hoy
        ha = int(h["max"] * 14)      # cada foco VIIRS ~375 m de lado (~14 ha)
        salida.append({
            "id": "fuego-" + re.sub(r"[^0-9-]+", "_", k), "fecha": h["inicio"], "cat": "incendio", "region": ("espana" if h["pais"] == "España" else "lusofonia" if h["pais"] == "Portugal" else "magreb" if h["pais"] in ("Marruecos", "Sáhara Occidental", "Guinea Ecuatorial")
                else "oriente" if h["pais"] in ORIENTE else "hispanoamerica"),
            "pais": h["pais"], "lugar": f"{h['lat']:.2f}, {h['lon']:.2f}", "lat": round(h["lat"], 3), "lon": round(h["lon"], 3),
            "prec": "satélite (375 m)", "grav": 3 if ha >= 2000 else 2 if ha >= 500 else 1, "ha": ha,
            "estado": "activo" if activo else "finalizado",
            "titulo": f"Incendio {'activo' if activo else 'sin focos en las últimas 24 h'} detectado por satélite ({h['focos']} focos, unas {ha} ha)",
            "fuentes": [{"medio": "NASA FIRMS", "url": f"https://firms.modaps.eosdis.nasa.gov/map/#d:24hrs;@{h['lon']:.2f},{h['lat']:.2f},10.0z"}],
        })
    print(f"Incendios: {len(focos)} focos en la zona, {len(salida)} incendios en el mapa")
    return salida

# ---------- Principal ----------
def main():
    os.makedirs(SALIDA, exist_ok=True)
    ruta_estado = os.path.join(SALIDA, "estado.json")
    estado = {"ultima": None, "sucesos": {}, "titulares": {}}
    if os.path.exists(ruta_estado):
        estado.update(json.load(open(ruta_estado, encoding="utf-8")))

    fin = ultima_franja()
    if estado["ultima"]:
        inicio = dt.datetime.strptime(estado["ultima"], "%Y%m%d%H%M%S") + dt.timedelta(minutes=15)
    else:
        inicio = fin - dt.timedelta(hours=RELLENO_H)
    inicio = max(inicio, fin - dt.timedelta(hours=RELLENO_H))
    lista = list(franjas(inicio, fin))
    print(f"Franjas nuevas: {len(lista)} ({inicio:%Y-%m-%d %H:%M} -> {fin:%Y-%m-%d %H:%M} UTC)")

    urls = [f"{BASE}/{t}.export.CSV.zip" for t in lista] + [f"{BASE}/{t}.translation.export.CSV.zip" for t in lista]
    nuevos = 0
    bajados = 0
    with ThreadPoolExecutor(8) as ex:
        for filas in ex.map(filas_zip, urls):
            if filas is None:
                continue
            bajados += 1
            for f in filas:
                e = procesar_fila(f)
                if not e:
                    continue
                clave = f'{e["cat"]}|{e["feature"]}|{e["fecha"]}'
                s = estado["sucesos"].get(clave)
                if not s:
                    s = {k: e[k] for k in ("cat", "region", "pais", "lugar", "lugar_completo", "lat", "lon", "prec", "fecha", "zona")}
                    if e.get("con"):
                        s["con"] = e["con"]
                    s.update({"grav": e["grav"], "urls": [], "nsrc": 0, "actores": [],
                              "visto": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
                    estado["sucesos"][clave] = s
                    nuevos += 1
                s["grav"] = max(s["grav"], e["grav"])
                s["nsrc"] += e["nsrc"]
                if e["url"] and e["url"] not in s["urls"] and len(s["urls"]) < 12:
                    s["urls"].append(e["url"])
                for a in e["actores"]:
                    if a not in s["actores"] and len(s["actores"]) < 4:
                        s["actores"].append(a)
    print(f"Sucesos nuevos agrupados: {nuevos}")
    if lista and bajados == 0:
        print("GDELT no ha respondido: no se toca nada y se reintenta en la próxima hora.")
        return

    # Olvida lo que ya cae fuera de la ventana
    corte = (fin - dt.timedelta(days=DIAS)).strftime("%Y-%m-%d")
    estado["sucesos"] = {k: v for k, v in estado["sucesos"].items() if v["fecha"] >= corte}
    vivas = {u for v in estado["sucesos"].values() for u in v["urls"]}
    estado["titulares"] = {u: t for u, t in estado["titulares"].items() if u in vivas}

    # Titulares para los sucesos más relevantes que aún no tienen
    def peso(v):
        return (len({dominio(u) for u in v["urls"]}), v["grav"], v["fecha"])
    pendientes = []
    for v in sorted(estado["sucesos"].values(), key=peso, reverse=True):
        for u in v["urls"][:2]:
            if not isinstance(estado["titulares"].get(u), dict):
                pendientes.append(u)
        if len(pendientes) >= MAX_TITULARES:
            break
    if pendientes:
        with ThreadPoolExecutor(16) as ex:
            for u, t in zip(pendientes, ex.map(titular, pendientes)):
                estado["titulares"][u] = t or {}

    # Salida para el mapa
    eventos = []
    for clave, v in estado["sucesos"].items():
        doms = []
        fuentes = []
        for u in v["urls"]:
            d = dominio(u)
            if d and d not in doms:
                doms.append(d)
                fuentes.append({"medio": d, "url": u})
        infos = [(u, _info(estado["titulares"].get(u))) for u in v["urls"]]
        tit = next((i["t"] for u, i in infos if i.get("t")), None)
        extra = {}
        con_img = next(((u, i) for u, i in infos if i.get("img") or i.get("yt") or i.get("vid")), None)
        if con_img:
            u, i = con_img
            extra["media"] = {k: i[k] for k in ("img", "yt", "vid") if i.get(k)}
            extra["media"].update({"de": dominio(u), "url": u})
        con_desc = next(((u, i) for u, i in infos if i.get("desc")), None)
        if con_desc:
            extra["resumen"] = {"t": con_desc[1]["desc"], "de": dominio(con_desc[0]), "url": con_desc[0]}
        if not tit:
            tit = f'{CAT_TXT[v["cat"]]} en {v["lugar_completo"] or v["lugar"]}'
            if v["actores"]:
                tit += " (" + ", ".join(a.title() for a in v["actores"][:2]) + ")"
        grupos = grupos_de(" ".join(v["actores"] + v["urls"] + [tit]))
        eventos.append({
            "id": re.sub(r"[^a-z0-9]+", "-", clave.lower())[:80], "fecha": v["fecha"], "cat": v["cat"],
            "region": v["region"], "pais": v["pais"] or "Aguas internacionales", "lugar": v["lugar_completo"] or v["lugar"],
            "lat": v["lat"], "lon": v["lon"], "prec": v["prec"], "grav": v["grav"], "zona": v["zona"],
            "titulo": tit, "fuentes": fuentes[:6], "visto": v.get("visto", ""), **({"grupos": grupos} if grupos else {}),
            **({"con": v["con"]} if v.get("con") else {}), **extra,
        })
    try:
        eventos += incendios(estado, fin.strftime("%Y-%m-%d"))
    except Exception as e:
        print("  aviso: incendios", e, file=sys.stderr)
    eventos.sort(key=lambda e: (e["fecha"], e["grav"]), reverse=True)

    estado["ultima"] = fin.strftime("%Y%m%d%H%M%S")
    zonas = json.load(open(os.path.join(os.path.dirname(__file__), "zonas.json"), encoding="utf-8"))
    salida = {"generado": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "origen": "gdelt",
              "nota": "Datos generados automáticamente a partir de GDELT. Cada suceso enlaza a sus noticias originales.",
              "eventos": eventos, "zonas": zonas}
    # Resumen de actividad por grupo y estado/provincia: últimos 30 días frente a los 30 anteriores
    hoy = fin.strftime("%Y-%m-%d")
    hace30 = (fin - dt.timedelta(days=30)).strftime("%Y-%m-%d")
    act = {}
    for e in eventos:
        for g in e.get("grupos", []):
            clave_g = (g, e["pais"], e["lugar"].split(",")[-2].strip() if e["lugar"].count(",") >= 1 else e["lugar"])
            a = act.setdefault(clave_g, {"grupo": g, "pais": e["pais"], "zona": clave_g[2], "ultimos30": 0, "anteriores30": 0, "lat": e["lat"], "lon": e["lon"]})
            a["ultimos30" if e["fecha"] >= hace30 else "anteriores30"] += 1
    salida["actividad_grupos"] = sorted(act.values(), key=lambda a: -a["ultimos30"])
    json.dump(salida, open(os.path.join(SALIDA, "eventos.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(estado, open(ruta_estado, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"Escrito {len(eventos)} sucesos en {SALIDA}/eventos.json")

if __name__ == "__main__":
    main()
