#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
armar_epg.py - Arma una guía de programación (EPG) a la medida de TU lista de TV.

El problema que resuelve: las guías públicas (epgshare01) llaman a los canales
"Canal.TVN.(Chile).cl", pero tu lista los llama "TVN.cl@SD". Como los nombres no
calzan, el reproductor no muestra nada. Este script:
  1) descarga varias guías (Chile, Argentina, México, España, EE.UU., etc.)
  2) empareja cada canal de TU lista con su canal en esas guías (por nombre)
  3) escribe UNA guía chica (epg.xml.gz) usando los MISMOS ids de tu lista
  4) a los canales sin guía les pone bloques "en vivo" para que no queden en blanco

Uso:
    python armar_epg.py --lista canales_epg.json
    python armar_epg.py --lista mi_backup_m3u4u.json        (también acepta backup de m3u4u)
    python armar_epg.py --lista lista_papa.m3u              (o un .m3u)
Resultado en la carpeta salida_epg/:  epg.xml.gz  y  epg_reporte.txt
"""
import argparse, datetime as dt, gzip, html, io, json, os, re, sys, tempfile, time, unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from xml.sax.saxutils import escape, quoteattr

EPGSHARE = "https://epgshare01.online/epgshare01/epg_ripper_{}.xml.gz"
# (clave, país, url, nombre_de_archivo_local). El orden es la prioridad cuando un canal
# existe en varias guías. Chile primero porque es tu zona horaria.
# PLUTO = guía oficial de Pluto TV (de i.mjh.nz); se empareja por el id de Pluto que va en la URL.
FUENTES = [(c, p, EPGSHARE.format(c), f"epg_ripper_{c}.xml.gz")
           for c, p in [("CL1", "cl"), ("AR1", "ar"), ("MX1", "mx"), ("ES1", "es"),
                        ("US2", "us"), ("CO1", "co"), ("PE1", "pe"), ("DIRECTVSPORTS1", "us")]]
FUENTES.append(("PLUTO", "pluto", "https://i.mjh.nz/PlutoTV/all.xml.gz", "pluto_all.xml.gz"))
RX_PLUTO = re.compile(r"(?:plu-|/channel/)([0-9a-f]{24})")
RX_HEX24 = re.compile(r"[0-9a-f]{24}")

# ---------------------------------------------------------------- normalización
PAIS = {"chile": "cl", "argentina": "ar", "mexico": "mx", "espana": "es", "spain": "es",
        "colombia": "co", "peru": "pe", "uruguay": "uy", "ecuador": "ec", "venezuela": "ve",
        "bolivia": "bo", "paraguay": "py", "brasil": "br", "brazil": "br"}
STOP = {"canal", "channel", "tv", "television", "de", "del", "la", "el", "los", "las", "en", "y",
        "and", "the", "hd", "sd", "fhd", "uhd", "latinoamerica", "latam", "panregional", "pacific",
        "atlantic", "north", "south", "andes", "east", "west", "feed", "live"}
LENGUA = {"espanol", "spanish", "castellano", "latino", "latina"}
# Reglas para nombres que cada guía escribe distinto (se aplican a ambos lados)
ALIAS = [
    (r"\bnat ?geo\b", "national geographic"),
    (r"\bcanal 13 de argentina\b|\bel trece\b|\bcanal trece\b", "trece"),
    (r"\bel nueve\b|\bcanal nueve\b", "nueve"),
    (r"\bchilevision\b", "chv"),
    (r"\bcine ?latino\b", "cinelatino"),
    (r"\bfilm (and|&) arts\b|\bfilm & arts\b", "film arts"),
    (r"\bdeutsche welle\b", "dw"),
    (r"\bnhk world( japan| premium| tv)?\b", "nhk world"),
    (r"\bwarner (channel|tv)\b", "warner"),
    (r"\btelevision publica\b|\btv publica\b", "tvpublica"),
    (r"\bdiscovery home (and|&) health\b", "discovery home health"),
    (r"\ba ?(and|&|\+) ?e\b", "ae"),
    (r"\btv ?5 ?monde\b", "tv5monde"),
    (r"\bcnn international\b|\bcnn internacional\b", "cnn internacional"),
    (r"\bhistoria\b", "history"),
    (r"\bcanal 24 horas\b", "24 horas"),
    (r"\bstar channel\b", "star"),
    (r"\bfox deportes\b", "fox deportes"),
    (r"\bespn deportes\b", "espn deportes"),
    (r"\bel gourmet\b", "elgourmet"),
    (r"\btve internacional\b.*", "tve internacional"),
    (r"\bclaro sports\b(?! \d)", "claro sports 1"),
    (r"\bclan tve\b", "clan"),
    (r"\bdisney jr\b", "disney junior"),
    (r"\bnick jr\b", "nick junior"),
]


def sin_acentos(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def claves(nombre):
    """Devuelve (clave_estricta, clave_suelta, pistas_de_pais) de un nombre de canal."""
    s = sin_acentos(html.unescape(nombre).lower())
    s = re.sub(r"\[[^\]]*\]", " ", s)                      # [Geo-blocked], [Not 24/7]
    s = re.sub(r"\b\d{3,4}[pi]\b|\b4k\b", " ", s)          # 1080p, 720p
    pistas = set()

    def paren(m):
        palabras = re.findall(r"[a-z0-9]+", m.group(1))
        if palabras and all(p in PAIS or p in STOP or p in {"latin", "america", "internacional"}
                            for p in palabras):
            pistas.update(PAIS[p] for p in palabras if p in PAIS)
            return " "
        return " " + m.group(1) + " "
    s = re.sub(r"\(x[a-z]{2,5}(?:-tdt)?\)", " ", s)        # (XHGC) indicativos de México
    s = re.sub(r"\(([^)]*)\)", paren, s)
    s = s.replace("&", " and ").replace("+", " plus ")
    s = re.sub(r"[._/\-:!¡]+", " ", s)
    s = re.sub(r"\blatin america\b|\bamerica latina\b", " ", s)
    for rx, rep in ALIAS:
        s = re.sub(rx, rep, s)
    s = re.sub(r"\binternational\b", "internacional", s)
    toks = re.findall(r"[a-z]+|\d+", s)
    for t in toks:
        if t in PAIS:
            pistas.add(PAIS[t])
    base = [t for t in toks if t not in STOP and t not in PAIS]
    if not base:
        base = [t for t in toks if t not in PAIS] or toks
    suelta = [t for t in base if t not in LENGUA] or base
    return "".join(sorted(set(base))), "".join(sorted(set(suelta))), pistas


def nombre_desde_id(i):
    """'Canal.TVN.(Chile).cl' -> 'Canal TVN (Chile)'"""
    i = re.sub(r"\.(cl|ar|mx|es|us2?|co|pe)$", "", i)
    return i.replace(".", " ")


# ---------------------------------------------------------------- tu lista
def descargar(url, intentos=3):
    ultimo = None
    for n in range(intentos):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:
            ultimo = e
            time.sleep(2 * (n + 1))
    raise RuntimeError(f"No pude descargar {url}: {ultimo}")


def id_pluto(url):
    m = RX_PLUTO.search(url or "")
    return m.group(1) if m else ""


def desde_backup_m3u4u(d):
    grupos = {g["fp"]: g["name"] for g in d.get("groups", [])}
    cust = d.get("customizations", [])
    ocultos = {c["fp"] for c in cust if c.get("isHidden") and c.get("type") == "channel"}
    g_ocultos = {c["fp"] for c in cust if c.get("isHidden") and c.get("type") == "group"}
    cambios = {c["fp"]: c for c in cust if c.get("type") == "channel"
               and not c.get("isCustom") and not c.get("isHidden")}
    out = []
    for c in d.get("channels", []):
        if c["fp"] in ocultos or c.get("groupFp") in g_ocultos:
            continue
        o = cambios.get(c["fp"], {})
        out.append(dict(nombre=o.get("name") or c["name"], id=o.get("epgId") or c.get("epgId") or "",
                        grupo=grupos.get(c.get("groupFp"), ""),
                        pluto=id_pluto(o.get("url") or c.get("url") or "")))
    for c in cust:
        if c.get("isCustom") and c.get("type") == "channel" and not c.get("isHidden"):
            out.append(dict(nombre=c.get("name") or "", id=c.get("epgId") or "",
                            grupo=grupos.get(c.get("targetGroupFp"), ""),
                            pluto=id_pluto(c.get("url") or "")))
    return out


def desde_m3u(texto):
    out, actual = [], None
    for linea in texto.splitlines():
        linea = linea.strip()
        if linea.startswith("#EXTINF"):
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', linea))
            actual = dict(nombre=linea.rsplit(",", 1)[-1].strip(), id=attrs.get("tvg-id", ""),
                          grupo=attrs.get("group-title", ""), pluto="")
            out.append(actual)
        elif linea and not linea.startswith("#") and actual is not None:
            actual["pluto"] = id_pluto(linea)
            actual = None
    return out


def leer_lista(ruta):
    if ruta.startswith("http"):
        raw = descargar(ruta).decode("utf-8", "ignore")
    else:
        raw = open(ruta, encoding="utf-8-sig", errors="ignore").read()
    s = raw.lstrip()
    if s[:1] in "[{":
        d = json.loads(s)
        if isinstance(d, list):
            return d, None
        lista = desde_backup_m3u4u(d)
        return lista, [dict(nombre=c["nombre"], id=c["id"], grupo=c["grupo"], pluto=c.get("pluto", ""))
                       for c in lista]
    return desde_m3u(raw), None


# ---------------------------------------------------------------- guías
def hora_utc(s, ajuste_h):
    """'20261202053000 -0300' -> datetime UTC (naive) + ajuste en horas."""
    s = s.strip()
    base = dt.datetime.strptime(s[:14].ljust(14, "0"), "%Y%m%d%H%M%S")
    m = re.search(r"([+-])(\d{2}):?(\d{2})", s[14:])
    if m:
        off = dt.timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
        base = base - off if m.group(1) == "+" else base + off
    return base + dt.timedelta(hours=ajuste_h)


def fmt(t):
    return t.strftime("%Y%m%d%H%M%S") + " +0000"


def leer_canales_guia(ruta):
    """Pasada 1: lista de canales de una guía -> {id: [nombres]}"""
    out = {}
    with gzip.open(ruta, "rb") as f:
        for _, el in ET.iterparse(f, events=("end",)):
            if el.tag == "channel":
                nombres = [nombre_desde_id(el.get("id", ""))]
                nombres += [(d.text or "").strip() for d in el.findall("display-name") if d.text]
                out[el.get("id", "")] = nombres
                el.clear()
            elif el.tag == "programme":
                el.clear()
    return out


def emparejar(lista, guias):
    """guias: [(clave, pais, {id: nombres})]. Devuelve {id_lista: (fuente_idx, id_guia, nivel)}
    nivel 3 = por id de Pluto, 2 = nombre exacto, 1 = nombre aproximado"""
    por_pluto = {}
    for k, (_, _, canales) in enumerate(guias):
        for gid in canales:
            m = RX_HEX24.search(gid.lower())
            if m:
                por_pluto.setdefault(m.group(0), (k, gid))
    indice = []      # por fuente: (estricta->[ids], suelta->[ids], pistas por id)
    for _, _, canales in guias:
        est, sue, pis = defaultdict(list), defaultdict(list), {}
        for gid, nombres in canales.items():
            ps = set()
            for n in nombres:
                e, s, p = claves(n)
                ps |= p
                if e and gid not in est[e]:
                    est[e].append(gid)
                if s and gid not in sue[s]:
                    sue[s].append(gid)
            pis[gid] = ps
        indice.append((est, sue, pis))

    resultado = {}
    for c in lista:
        if not c["id"] or c["id"] in resultado:
            continue
        if c.get("pluto") and c["pluto"] in por_pluto:
            k, gid = por_pluto[c["pluto"]]
            resultado[c["id"]] = (k, gid, 3)
            continue
        e, s, pistas_nombre = claves(c["nombre"])
        # pista fuerte: el país del id de iptv-org (TVN.cl@SD, Historia.es@SD)
        pistas_id = set()
        m = re.search(r"\.([a-z]{2})(@|$)", c["id"])
        if m and m.group(1) in set(PAIS.values()):
            pistas_id = {m.group(1)}
        pistas = pistas_nombre | pistas_id
        mejor = None
        for k, (clave_fuente, pais_fuente, _) in enumerate(guias):
            est, sue, pis = indice[k]
            for nivel, tabla, clave in ((2, est, e), (1, sue, s)):
                for gid in tabla.get(clave, []):
                    cand_pistas = pis[gid]
                    coincide = 1 if (pistas & cand_pistas) else 0
                    conflicto = 1 if (pistas_id and cand_pistas and not (pistas_id & cand_pistas)) else 0
                    fuente_ok = 1 if pais_fuente in pistas else 0
                    # sin pista de país, un canal con país explícito distinto al de la fuente rara vez sirve
                    llave = (nivel, coincide - conflicto, fuente_ok, -k)
                    if mejor is None or llave > mejor[0]:
                        mejor = (llave, k, gid, nivel)
        if mejor:
            resultado[c["id"]] = (mejor[1], mejor[2], mejor[3])
    return resultado


# ---------------------------------------------------------------- principal
def main():
    ap = argparse.ArgumentParser(description="Arma un EPG a medida para tu lista de TV")
    ap.add_argument("--lista", required=True, help="canales_epg.json, backup de m3u4u (.json), .m3u o URL")
    ap.add_argument("--out", default="salida_epg")
    ap.add_argument("--local", help="carpeta con epg_ripper_XX.xml.gz ya descargados (opcional)")
    ap.add_argument("--fuentes", help="ej. CL1,AR1,MX1 (por defecto todas las configuradas)")
    ap.add_argument("--shift", type=float, default=0.0, help="correr horarios N horas (si ves desfase)")
    ap.add_argument("--dias", type=int, default=7, help="días hacia adelante a conservar / rellenar")
    ap.add_argument("--sin-relleno", action="store_true", help="no inventar bloques 'en vivo' para canales sin guía")
    a = ap.parse_args()

    lista, saneada = leer_lista(a.lista)
    lista = [c for c in lista if c.get("nombre")]
    os.makedirs(a.out, exist_ok=True)
    if saneada is not None:       # viene de un backup de m3u4u: guardar versión sin tokens ni urls
        ruta = os.path.join(a.out, "canales_epg.json")
        json.dump(saneada, open(ruta, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"Lista limpia guardada en {ruta}  (esta es la que puedes subir a GitHub)")
    sin_id = [c for c in lista if not c["id"]]
    lista = [c for c in lista if c["id"]]
    print(f"Canales en tu lista: {len(lista)} (sin id: {len(sin_id)})")

    # --- descargar / abrir guías
    elegidas = [x for x in FUENTES if not a.fuentes or x[0] in a.fuentes.split(",")]
    tmp = tempfile.mkdtemp(prefix="epg_")
    guias = []
    for clave, pais, url, archivo in elegidas:
        ruta = os.path.join(a.local, archivo) if a.local else os.path.join(tmp, archivo)
        try:
            if not a.local:
                print(f"Descargando guía {clave}...", flush=True)
                open(ruta, "wb").write(descargar(url))
            canales = leer_canales_guia(ruta)
            guias.append((clave, pais, canales, ruta))
            print(f"  {clave}: {len(canales)} canales")
        except Exception as e:
            print(f"  [aviso] {clave} no disponible: {e}")
    if not guias:
        sys.exit("No pude obtener ninguna guía. Revisa tu conexión o usa --local.")

    pares = emparejar(lista, [(g[0], g[1], g[2]) for g in guias])

    # --- escribir guía
    ahora = dt.datetime.utcnow()
    desde, hasta = ahora - dt.timedelta(hours=3), ahora + dt.timedelta(days=a.dias)
    necesarios = defaultdict(lambda: defaultdict(list))        # fuente -> id_guia -> [ids lista]
    for iid, (k, gid, _) in pares.items():
        necesarios[k][gid].append(iid)

    unicos = {}
    for c in lista:
        unicos.setdefault(c["id"], c)
    ruta_xml = os.path.join(a.out, "epg.xml.gz")
    n_prog = 0
    with gzip.open(ruta_xml, "wt", encoding="utf-8", compresslevel=9) as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="armar_epg.py">\n')
        for iid, c in unicos.items():
            out.write(f"<channel id={quoteattr(iid)}><display-name>{escape(c['nombre'])}</display-name></channel>\n")
        for k, (clave, pais, canales, ruta) in enumerate(guias):
            if not necesarios[k]:
                continue
            with gzip.open(ruta, "rb") as f:
                for _, el in ET.iterparse(f, events=("end",)):
                    if el.tag != "programme":
                        if el.tag == "channel":
                            el.clear()
                        continue
                    destinos = necesarios[k].get(el.get("channel"))
                    if destinos:
                        try:
                            ini, fin = hora_utc(el.get("start"), a.shift), hora_utc(el.get("stop") or el.get("start"), a.shift)
                        except Exception:
                            el.clear(); continue
                        if fin >= desde and ini <= hasta:
                            el.set("start", fmt(ini)); el.set("stop", fmt(fin))
                            for iid in destinos:
                                el.set("channel", iid)
                                el.tail = None
                                out.write(ET.tostring(el, encoding="unicode") + "\n")
                                n_prog += 1
                    el.clear()
        # relleno para canales sin guía
        sin_guia = [iid for iid in unicos if iid not in pares]
        if not a.sin_relleno:
            t0 = ahora.replace(minute=0, second=0, microsecond=0)
            t0 -= dt.timedelta(hours=t0.hour % 3)
            for iid in sin_guia:
                nombre = escape(unicos[iid]["nombre"])
                t = t0 - dt.timedelta(hours=3)
                while t < hasta:
                    out.write(f'<programme start="{fmt(t)}" stop="{fmt(t + dt.timedelta(hours=3))}" channel={quoteattr(iid)}>'
                              f'<title lang="es">{nombre} - en vivo</title>'
                              f'<desc lang="es">Este canal no tiene guía de programación publicada.</desc></programme>\n')
                    t += dt.timedelta(hours=3)
        out.write("</tv>\n")

    # --- reporte
    nombres_guia = {(k, gid): nombres[-1] if nombres else gid
                    for k, g in enumerate(guias) for gid, nombres in g[2].items()}
    lineas = [f"Canales en tu lista: {len(unicos)}",
              f"Con guía real: {len(pares)}  |  Sin guía (relleno 'en vivo'): {len(unicos) - len(pares)}",
              f"Programas escritos: {n_prog}", "", "=== CON GUÍA (canal tuyo -> canal de la guía) ==="]
    for iid, (k, gid, nivel) in sorted(pares.items(), key=lambda x: unicos[x[0]]["nombre"].lower()):
        lineas.append(f"[{guias[k][0]}{'' if nivel >= 2 else ' aprox'}] {unicos[iid]['nombre']}  ->  {nombres_guia[(k, gid)]}")
    lineas += ["", "=== SIN GUÍA ==="] + [f"{unicos[i]['nombre']}  ({i})" for i in unicos if i not in pares]
    if sin_id:
        lineas += ["", "=== SIN ID (no se puede asociar guía) ==="] + [c["nombre"] for c in sin_id]
    open(os.path.join(a.out, "epg_reporte.txt"), "w", encoding="utf-8").write("\n".join(lineas))
    print(f"\nListo: {len(pares)} de {len(unicos)} canales con guía real | {ruta_xml} "
          f"({os.path.getsize(ruta_xml) / 1e6:.1f} MB)")
    print("Detalle en", os.path.join(a.out, "epg_reporte.txt"))


if __name__ == "__main__":
    main()
