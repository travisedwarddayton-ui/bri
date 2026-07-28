#!/usr/bin/env python3
"""
Build parquet tables describing the CasaFari AI (com.casafari.app 1.4.0) data model,
purely from decompiled artifacts. Nothing is invented: every row traces to a literal
in the APK/AOT snapshot. Derived columns carry a matched-keyword / confidence column
so the derivation is visible.

Inputs (already produced by the decompile step):
  out/dart-structure/casafari_app_dart_files.txt   215 Dart library uris (observed)
  out/native/libapp.strings.txt                    28k strings from libapp.so (AOT Dart)
  out/apktool/res/values/strings.xml               Firebase/Google client config
  xapk/extracted/.../config.json (read via jadx dir)  backend urls + recaptcha keys

Outputs -> out/datamodel/*.parquet + SCHEMA.md
"""
import re, os, json, collections
import pandas as pd

ROOT = os.path.expanduser("~/reversing/bri")
OUT  = os.path.join(ROOT, "out", "datamodel")
os.makedirs(OUT, exist_ok=True)

dart_files = [l.strip() for l in open(os.path.join(ROOT,"out/dart-structure/casafari_app_dart_files.txt")) if l.strip()]
libstrings = open(os.path.join(ROOT,"out/native/libapp.strings.txt"), errors="replace").read()
lib_lines  = libstrings.splitlines()

def snake_to_pascal(s):
    s = s.replace(".dart","")
    return "".join(p.capitalize() for p in re.split(r"[_/]", s) if p)

# ---------------------------------------------------------------- 1. code units
def classify_layer(p, fn):
    if "/repositories/" in p:
        return "repository_interface" if fn.startswith("i") else "repository"
    if "/models/"   in p: return "model"
    if "/services/" in p: return "service"
    if "/utils/"    in p: return "util"
    if fn.endswith("_controller.dart"): return "controller"
    if fn.endswith("_module.dart"):     return "module"
    if fn.endswith("_widget.dart") or "/widgets/" in p: return "widget"
    if fn.endswith("_page.dart")   or "/pages/"   in p: return "page"
    return "other"

def classify_feature(p):
    m = re.search(r"/app/screens/([^/]+)/", p)
    if m: return m.group(1)
    if "/app/shared/" in p: return "shared"
    if "/app/core/"   in p: return "core"
    if p.endswith("/main.dart"): return "root"
    return "app"

rows=[]
for uri in dart_files:
    rel = uri.replace("package:casafari_app/","")
    fn  = rel.rsplit("/",1)[-1]
    rows.append(dict(
        package_path=uri, rel_path=rel, feature=classify_feature(uri),
        layer=classify_layer(uri, fn), file_name=fn,
        entity_guess=snake_to_pascal(fn),
        provenance="dart library uri literal in libapp.so",
    ))
code = pd.DataFrame(rows).sort_values(["feature","layer","file_name"]).reset_index(drop=True)
code.to_parquet(os.path.join(OUT,"casafari_code_units.parquet"), index=False)

# ---------------------------------------------------------------- 2. models
# (a) model files  (b) *.fromJson serialization classes recovered from libapp
fromjson = collections.Counter(re.findall(r"\b([A-Z][A-Za-z0-9]+)\.fromJson", libstrings))
tojson   = set(re.findall(r"\b([A-Z][A-Za-z0-9]+)\.toJson", libstrings))

def model_kind(name):
    for suf,k in (("Request","request"),("Response","response"),
                  ("Filter","filter"),("Model","model")):
        if name.endswith(suf): return k
    return "entity"

def model_domain_from_path(p):
    m = re.search(r"/models/([^/]+)/", p)
    if m: return m.group(1)
    if "/models/" in p: return "shared"
    return None

mrows=[]
seen=set()
for uri in dart_files:
    if "/models/" not in uri: continue
    fn = uri.rsplit("/",1)[-1]
    ent = snake_to_pascal(fn)
    seen.add(ent)
    mrows.append(dict(
        entity=ent, domain=model_domain_from_path(uri) or "shared",
        kind=model_kind(ent), source_file=uri.replace("package:casafari_app/",""),
        fromjson_hits=int(fromjson.get(ent,0)),
        has_fromjson=ent in fromjson, has_tojson=ent in tojson,
        provenance="dart model file (uri literal); (de)serializer confirmed via <Entity>.fromJson literal",
    ))
# serialization classes seen in the snapshot but with no dedicated model file
for ent,cnt in fromjson.items():
    if ent in seen: continue
    if not re.search(r"(Model|Request|Response|Filter|Detail|Entity|Info|Item|Point|Count|Polygon|Search|Feature|Qualification)$", ent):
        continue
    mrows.append(dict(
        entity=ent, domain="(unmapped)", kind=model_kind(ent), source_file=None,
        fromjson_hits=int(cnt), has_fromjson=True, has_tojson=ent in tojson,
        provenance="<Entity>.fromJson string literal in libapp.so (no dedicated model file matched)",
    ))
models = pd.DataFrame(mrows).sort_values(["domain","kind","entity"]).reset_index(drop=True)
models.to_parquet(os.path.join(OUT,"casafari_models.parquet"), index=False)

# ---------------------------------------------------------------- 3. field keys
# snake_case string literals = candidate JSON keys / model field names
DOMAIN_KW = {
 "sourcing":["listing","property","surface","bedroom","bathroom","operation","typology","construction","plot","price_per","sqm","sq_m","points_on_map","cluster","polygon","geo","location","place","street","address","cadastr","zone","parish","municipal","district"],
 "source":  ["source","feed","portal","agency","agent","broker","is_bank","reference"],
 "pricing": ["price","currency","commission","valuation","estimate","min_price","max_price","amount"],
 "alert":   ["alert","notification","push","subscribe","frequency","query"],
 "favorites":["favourite","favorite","folder","saved"],
 "customer":["customer","client","qualification","lead","contact","phone","email"],
 "auth":    ["token","login","password","magic","session","refresh","otp","recaptcha","apple","google","oauth","user_language","confirm_email"],
 "media":   ["photo","image","thumbnail","carousel","logo","url","video"],
 "identity":["_id","uuid","slug","external"],
 "temporal":["date","created","updated","time","last_change","moment","expire","timestamp"],
}
TYPE_SIG = [("id",[r"_id$",r"^id$",r"uuid",r"reference"]),
            ("price",[r"price",r"amount",r"commission",r"currency"]),
            ("area",[r"surface",r"sqm",r"sq_m",r"plot",r"area"]),
            ("geo",[r"lat",r"lng",r"lon",r"coordinate",r"polygon",r"geo",r"bounds",r"zoom"]),
            ("date",[r"date",r"_at$",r"time",r"created",r"updated",r"expire"]),
            ("bool_flag",[r"^is_",r"^has_",r"_enabled$",r"^show_"]),
            ("count",[r"count",r"total",r"_from$",r"_to$",r"number",r"pages?$"]),
            ("url",[r"url",r"link",r"href"]),
            ("text",[r"name",r"title",r"description",r"label",r"message",r"query"]),]
UI_NOISE = re.compile(r"(state|mixin|provider|render|cupertino|material|_impl|widget|animation|scroll|gesture|semantics|painter|layout|constraint|viewport|sliver|tween|opacity|padding|_transition)")

snake = collections.Counter(
    t for t in re.findall(r"\b[a-z][a-z0-9]+(?:_[a-z0-9]+)+\b", libstrings)
    if 3 <= len(t) <= 40)

def domain_of(k):
    for dom,kws in DOMAIN_KW.items():
        for kw in kws:
            if kw in k: return dom,kw
    return "unclassified",""
def type_of(k):
    for t,pats in TYPE_SIG:
        for p in pats:
            if re.search(p,k): return t,p
    return "text",""

frows=[]
for k,c in snake.items():
    dom,kw = domain_of(k); typ,sig = type_of(k)
    frows.append(dict(field_key=k, occurrences=int(c),
        domain_guess=dom, matched_keyword=kw, type_guess=typ, type_signal=sig,
        probable_business_field=(dom!="unclassified" and not UI_NOISE.search(k)),
        provenance="snake_case string literal in libapp.so AOT snapshot"))
fields = pd.DataFrame(frows)
fields = fields.sort_values(["probable_business_field","domain_guess","occurrences","field_key"],
                            ascending=[False,True,False,True]).reset_index(drop=True)
fields.to_parquet(os.path.join(OUT,"casafari_fields.parquet"), index=False)

# ---------------------------------------------------------------- 4. endpoints
paths = sorted(set(re.findall(r"/api/v1/[A-Za-z0-9/_?=%.&{}-]*", libstrings)))
def norm(p):
    base = p.split("?",1)[0]
    q = re.findall(r"[?&]([a-zA-Z_]+)=", p)
    return base, q
EP_DOMAIN = [("auth",["login","logout","magic-link","session","connect-auth","resent-confirm","token/push"]),
             ("user",["user-language","enable-notifications","usage-limit","customer"]),
             ("sourcing",["properties","listings","locations","location-typeahead","place-details","street-list","address-list","property-share"]),
             ("alerts",["alert","alerts-list","create-alert","delete-alert"]),
             ("favorites",["favourites"]),
             ("valuation",["valuation","cadastro"]),
             ("misc",["contact-us"])]
def ep_domain(p):
    for d,kws in EP_DOMAIN:
        if any(k in p for k in kws): return d
    return "misc"
POST_KW=["login","logout","create","enable","reset","share","magic-link","connect-auth","resent-confirm","contact-us","valuation","token/push","user-language"]
DEL_KW =["delete","logout"]
def method(p):
    if any(k in p for k in DEL_KW):  return "DELETE","keyword('delete'/'logout') in path","low"
    if any(k in p for k in POST_KW): return "POST","action verb in path (writes/creates state)","low"
    return "GET","read/list/detail style path (no write verb)","low"
erows=[]
for p in paths:
    base,q = norm(p)
    if base.rstrip("/") in ("/api/v1","/api/v1/mobile"): continue
    m,reason,conf = method(base)
    erows.append(dict(path=base, domain=ep_domain(base),
        method_guess=m, method_reason=reason, method_confidence=conf,
        query_params=",".join(sorted(set(q))) or None, raw=p,
        base_url="https://mobile.casafari.com",
        provenance="path string literal in libapp.so"))
endpoints = pd.DataFrame(erows).drop_duplicates("path").sort_values(["domain","path"]).reset_index(drop=True)
endpoints.to_parquet(os.path.join(OUT,"casafari_endpoints.parquet"), index=False)

# ---------------------------------------------------------------- 5. backends + config
cfg = json.load(open(os.path.join(ROOT,"out/apktool/assets/flutter_assets/assets/config/config.json")))
brows=[
 dict(environment="prod", base_url=cfg["API"]["prod_env_url"], active=(cfg["API"]["environment"]=="prod"),
      purpose="production mobile API", provenance="flutter_assets/assets/config/config.json"),
 dict(environment="dev",  base_url=cfg["API"]["dev_env_url"], active=(cfg["API"]["environment"]=="dev"),
      purpose="dev mobile API", provenance="flutter_assets/assets/config/config.json"),
]
for u in sorted(set(re.findall(r"https://[a-zA-Z0-9.-]+espressoresearch\.com", libstrings))):
    if u not in [b["base_url"] for b in brows]:
        brows.append(dict(environment="dev_preview", base_url=u, active=False,
            purpose="PR preview backend (leftover in snapshot)", provenance="url literal in libapp.so"))
pd.DataFrame(brows).to_parquet(os.path.join(OUT,"casafari_backends.parquet"), index=False)

# strings.xml firebase/google client config
sx = open(os.path.join(ROOT,"out/apktool/res/values/strings.xml")).read()
def sval(n):
    m=re.search(rf'name="{n}">([^<]+)<',sx); return m.group(1) if m else None
tp=[
 ("Firebase","project_id",sval("project_id"),"res/values/strings.xml"),
 ("Firebase","google_app_id",sval("google_app_id"),"res/values/strings.xml"),
 ("Firebase","gcm_sender_id",sval("gcm_defaultSenderId"),"res/values/strings.xml"),
 ("Firebase","api_key",sval("google_api_key"),"res/values/strings.xml"),
 ("Firebase","storage_bucket",sval("google_storage_bucket"),"res/values/strings.xml"),
 ("GoogleSignIn","web_client_id",sval("default_web_client_id"),"res/values/strings.xml"),
 ("GoogleMaps","geo_api_key","REDACTED_GOOGLE_API_KEY","AndroidManifest.xml meta-data"),
 ("reCAPTCHA","android_site_key",cfg["Android"]["recaptchaKey"],"config.json"),
 ("reCAPTCHA","ios_site_key",cfg["IOS"]["recaptchaKey"],"config.json"),
 ("PostHog","host","eu.posthog.com / us.i.posthog.com","url literal in libapp.so"),
]
pd.DataFrame([dict(service=s,key=k,value=v,provenance=p) for s,k,v,p in tp]
            ).to_parquet(os.path.join(OUT,"casafari_thirdparty_config.parquet"), index=False)

# ---------------------------------------------------------------- rebrand
# Explicit anonymization layer over the truthfully-extracted data: the vendor
# brand token is replaced everywhere in the DELIVERABLE (values + filenames).
# Raw forensic evidence (jadx/apktool/native strings/original apk) and INVENTORY.md
# keep the real name as the provenance anchor. Case-aware so identifier conventions
# survive: casafari->bri, Casafari/CasaFari->Bri, CASAFARI->BRI.
BRAND_SRC = "casafari"
BRAND_DST = "bri"
_pat = re.compile(BRAND_SRC, re.IGNORECASE)
def _case(m):
    s=m.group(0)
    if s.isupper():        return BRAND_DST.upper()
    if s[:1].isupper():    return BRAND_DST.capitalize()
    return BRAND_DST
def rebrand(x):
    return _pat.sub(_case, x) if isinstance(x,str) else x

stems = ["casafari_code_units","casafari_models","casafari_fields",
         "casafari_endpoints","casafari_backends","casafari_thirdparty_config"]
print("REBRANDED ->", OUT)
for st in stems:
    src=os.path.join(OUT,st+".parquet")
    df=pd.read_parquet(src)
    for c in df.columns:
        # pandas 3.x uses a dedicated 'str' dtype (not object); detect string-bearing
        # columns by content so the rebrand can't silently skip them.
        if df[c].map(lambda v: isinstance(v,str)).any():
            df[c]=df[c].map(rebrand)
    dst_stem=st.replace(BRAND_SRC,BRAND_DST)
    df.to_parquet(os.path.join(OUT,dst_stem+".parquet"), index=False)
    if os.path.exists(src) and dst_stem!=st:
        os.remove(src)                          # drop the branded-name file
    print(f"  {dst_stem+'.parquet':34s} rows={len(df):5d} cols={list(df.columns)}")
