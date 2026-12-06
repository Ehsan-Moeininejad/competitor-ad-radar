"""Turn raw page records into normalized ad observations (rule-based, no LLM needed)."""
import re

from util import domain_of, load_yaml, norm_text, root_domain, strip_tracking, unwrap_redirect, utm_of

IAB = {(300, 250): "MPU 300x250", (336, 280): "Large rect 336x280", (728, 90): "Leaderboard 728x90",
       (970, 90): "Super leaderboard 970x90", (970, 250): "Billboard 970x250", (160, 600): "Skyscraper 160x600",
       (300, 600): "Half page 300x600", (320, 50): "Mobile banner 320x50", (320, 100): "Large mobile 320x100",
       (468, 60): "Banner 468x60", (250, 250): "Square 250x250", (300, 100): "300x100", (120, 600): "Skyscraper 120x600"}
PLACEMENT_FA = {"popup": "پاپ‌آپ / اینترستیشال", "sticky": "استیکی (چسبان)", "header": "هدر", "above_fold": "بالای صفحه",
                "in_content": "داخل متن", "in_feed": "بین فید/لیست", "sidebar": "سایدبار", "below_fold": "پایین صفحه", "footer": "فوتر"}
FORMAT_FA = {"native": "نیتیو / پیشنهاد محتوا", "display": "بنر نمایشی", "sticky_banner": "بنر استیکی", "interstitial": "اینترستیشال/پاپ‌آپ",
             "video": "ویدیو", "text": "متنی", "reportage": "رپورتاژ", "push": "پوش نوتیفیکیشن"}
CAMPAIGN_FA = {"retargeting": "ریتارگتینگ", "promo": "پروموشن/تخفیف", "gamified": "گیمیفیکیشن (گردونه/قرعه‌کشی)",
               "app_install": "نصب اپ", "lead_gen": "لیدجن (فرم)", "installment": "اقساط/BNPL", "product": "محصول‌محور",
               "brand": "برندینگ/آگاهی", "campaign_landing": "لندینگ کمپین", "targeted": "هدف‌گیری مخاطب (Audience)", "native_content": "محتوای نیتیو", "seasonal": "مناسبتی", "unknown": "نامشخص"}
APP_HOSTS = ("play.google.com", "apps.apple.com", "cafebazaar.ir", "myket.ir", "sibapp.com", "adtrace.io", "metrix.ir",
             "adjust.com", "app.adjust.com", "onelink.me", "appsflyer.com", "sibche.com")
SEASONAL = re.compile(r"نوروز|یلدا|بلک.?فرایدی|black.?friday|جمعه.?سیاه|شب.?یلدا|مهر|بازگشایی.?مدارس|رمضان|عید|فصل|پاییز|زمستان|تابستان|بهار|حراج.?(فصل|پایان)", re.I)
PROMO = re.compile(r"تخفیف|حراج|ارزان|off|sale|٪|%|رایگان|هدیه|کش.?بک|cashback", re.I)
GAMI = re.compile(r"گردونه|قرعه.?کشی|شانس|برنده.?شو|جایزه|بچرخون", re.I)
INSTALL = re.compile(r"اقساط|قسطی|اعتباری|بدون.?پیش.?پرداخت|bnpl|اسنپ.?پی|پرداخت.?بعد", re.I)


LABELS = set(load_yaml("ad_networks.yaml").get("labels", []))


_CATS = load_yaml("categories.yaml").get("keywords", {})


def ad_category(text: str, fallback: str) -> str:
    """Which product category is this ad selling? (keyword vote, falls back to the advertiser's vertical)"""
    t = norm_text(text).lower()
    best, score = None, 0
    for cat, words in _CATS.items():
        sc = sum(1 for w in words if w.lower() in t)
        if cat == "marketplace":
            sc *= 0.5          # generic shopping words only win when nothing specific matches
        if sc > score:
            best, score = cat, sc
    return best or fallback or "other"


def daypart(run_id: str) -> str:
    try:
        h = int(str(run_id)[:2])
    except ValueError:
        return "other"
    return "morning" if h < 12 else "noon" if h < 17 else "evening"


DAYPART_FA = {"morning": "صبح", "noon": "ظهر", "evening": "عصر/شب", "other": "—"}


class Brands:
    def __init__(self):
        cfg = load_yaml("competitors.yaml")
        self.verticals = cfg.get("verticals", {})
        self.brands = cfg.get("brands", [])
        self.by_domain, self.by_label, self.names = {}, {}, []
        for b in self.brands:
            for d in b.get("domains") or []:
                rd = root_domain(domain_of(d))
                self.by_domain[rd] = b
                self.by_label.setdefault(rd.split(".")[0], b)
            names = (b.get("names") or []) + [b["name"]]
            if b.get("text_match") is False:   # generic word (e.g. «دیوار» = wall): only multi-word phrases, never the bare word
                names = [n for n in names if n != b["name"] and len(norm_text(n).split()) >= 2]
            for n in names:
                if len(n) >= 3:
                    self.names.append((norm_text(n).lower(), b))
        self.names.sort(key=lambda x: -len(x[0]))
        self.auto = cfg.get("auto_detect", {})

    def by_dom(self, dom):
        if not dom:
            return None
        rd = root_domain(dom)
        b = self.by_domain.get(rd)
        if b:
            return b
        # many Iranian sites moved between .com and .ir (same brand, other TLD): match on the name part
        lab = rd.split(".")[0]
        if len(lab) >= 5 and rd.rsplit(".", 1)[-1] in ALT_TLDS:
            return self.by_label.get(lab)
        return None

    def by_text(self, text):
        t = " " + norm_text(text).lower() + " "
        for n, b in self.names:
            if re.search(rf"(?<![\w\u0600-\u06FF]){re.escape(n)}(?![\w\u0600-\u06FF])", t):
                return b
        return None


ALT_TLDS = ("com", "ir", "co", "net", "org", "io", "app", "shop", "gold")
# alt texts / widget chrome that are not ad copy
JUNK_TITLE = re.compile(r"^(ad ?image|adv?_?logo|yektanet[\w -]*|video ?player|advertisement|ads?|image|banner|logo|close|بستن|×|✕|"
                        r"تبلیغات|تبلیغ|آگهی|رپورتاژ آگهی|اطلاعات بیشتر|\{.*\}|\[.*\]|null|undefined|tlyn)$", re.I)
TITLE_TAIL = re.compile(r"\s*(✕|×|اطلاعات بیشتر|بیشتر بخوانید|کلیک کنید)\s*$")
ASSET_RE = re.compile(r"/assets/(?:image|gif|video)/(?:[^/]*/)*?([^/]+?)--([0-9a-f]{8})[0-9a-f-]*", re.I)


def clean_title(t: str) -> str:
    t = norm_text(t or "")
    for _ in range(2):
        t = TITLE_TAIL.sub("", t).strip()
    return "" if (len(t) < 3 or JUNK_TITLE.match(t.replace("\u200c", " ").strip())) else t


def asset_id(img: str) -> str:
    """Network creative id from the image URL (Yektanet panel-cdn: .../assets/image/<name>--<uuid>/...)."""
    m = ASSET_RE.search(img or "")
    return f"{m.group(1)[:40]}--{m.group(2)}" if m else ""


def placement_of(sl, page):
    r, vw, vh = sl["rect"], page.get("vw") or 390, page.get("vh") or 844
    ph = page.get("page_h") or 5000
    if sl.get("fixed"):
        floating = sl.get("vtop", 0) > 40 and sl.get("vbottom", vh) < vh - 40
        if r["w"] * r["h"] > 0.35 * vw * vh or (floating and r["h"] > 120):
            return "popup"
    if sl.get("fixed") or sl.get("sticky"):
        return "sticky"
    if sl.get("inHeader") or r["y"] < 170:
        return "header"
    if sl.get("inArticle"):
        return "in_content"
    if sl.get("inAside") or (vw > 900 and r["w"] <= 0.35 * vw and (r["x"] > 0.62 * vw or r["x"] + r["w"] < 0.38 * vw)):
        return "sidebar"
    if sl.get("inFooter") or r["y"] > ph - 900:
        return "footer"
    if r["y"] < vh:
        return "above_fold"
    if sl.get("inList"):
        return "in_feed"
    return "below_fold"


def format_of(sl, placement):
    if placement == "popup":
        return "interstitial"
    if sl.get("hasVideo"):
        return "video"
    if placement == "sticky":
        return "sticky_banner"
    crs = sl.get("creatives") or []
    titled = [c for c in crs if len((c.get("title") or "")) > 12]
    if sl.get("kind") == "network_widget" and (len(crs) >= 2 or titled):
        return "native"
    if crs and not any(c.get("img") for c in crs) and titled and not sl.get("iframeHost"):
        return "text"
    return "display"


def size_of(sl):
    m = sl.get("media") or {}
    w, h = (m["w"], m["h"]) if m.get("w") and m["w"] < sl["rect"]["w"] * 0.9 else (sl["rect"]["w"], sl["rect"]["h"])
    for (iw, ih), name in IAB.items():
        if abs(w - iw) <= 8 and abs(h - ih) <= 8:
            return name
    if w >= 340 and h <= 130:
        return f"Wide banner ~{round(w, -1)}x{round(h, -1)}"
    return f"Custom ~{round(w, -1)}x{round(h, -1)}"


NET_ROOTS = {root_domain(h) for n in load_yaml("ad_networks.yaml").get("networks", {}).values() for h in (n.get("hosts") or [])}


def observations(pages: list, brands: Brands, tracking_params: list, run_id: str, landings: dict) -> list:
    obs = []
    for p in pages:
        if not p.get("ok"):
            continue
        api_by_title = {norm_text(a.get("title", ""))[:40]: a for a in p.get("api_ads", []) if a.get("title")}
        for sl in p["slots"]:
            if sl.get("empty"):
                continue
            plc = placement_of(sl, p)
            fmt = format_of(sl, plc)
            crs = sl.get("creatives") or [{}]
            size = f"Native widget ×{len(crs)}" if fmt == "native" else size_of(sl)
            share = 1 / max(1, len(crs[:6]))   # a widget is one slot: its items split one impression
            for ci, c in enumerate(crs[:6]):
                title = norm_text(c.get("title", ""))
                if title in LABELS:
                    title = ""
                for lb in ("تبلیغات ", "آگهی ", "Advertisement "):
                    if title.startswith(lb):
                        title = title[len(lb):]
                title = clean_title(title)
                href = c.get("href") or ""
                if not href and title:
                    a = api_by_title.get(title[:40])
                    if a:
                        href = a["landing"]
                real = unwrap_redirect(href) if href else ""
                if real and root_domain(domain_of(real)) in {root_domain(p["domain"]), root_domain(p.get("host") or p["domain"])}:
                    continue  # house ad / internal promo
                clean = strip_tracking(real, tracking_params) if real else ""
                land = landings.get(clean) or {}
                adv_dom = root_domain(domain_of(real)) if real else ""
                if adv_dom in NET_ROOTS:   # still the ad network's click URL → advertiser unknown (text / vision decide)
                    adv_dom = ""
                # short links / trackers (l.azki.com, mfid.ir…) → use the domain the landing actually resolved to
                if land.get("final_domain") and root_domain(land["final_domain"]) != adv_dom and not land.get("error") and root_domain(land["final_domain"]) not in NET_ROOTS:
                    adv_dom = root_domain(land["final_domain"])
                brand = brands.by_dom(adv_dom) or brands.by_text(title + " " + (land.get("title") or ""))
                utm = utm_of(real) if real else {}
                o = {
                    "run": run_id, "daypart": daypart(run_id), "domain": p["domain"], "session": p["session"], "page": p["kind"],
                    "network": sl.get("network") or "direct", "source": sl.get("kind"), "placement": plc, "format": fmt,
                    "size": size, "x": sl["rect"]["x"], "y": sl["rect"]["y"], "w": sl["rect"]["w"], "h": sl["rect"]["h"],
                    "title": title[:200], "cta": c.get("cta", ""), "price": c.get("price", ""), "discount": c.get("discount", ""),
                    "landing": clean[:400], "adv_domain": adv_dom, "utm": utm,
                    "brand": brand["name"] if brand else "", "level": brand.get("level") if brand else "",
                    "vertical": brand.get("vertical") if brand else "",
                    "shot": c.get("shot") or (sl.get("shot") if len(crs) == 1 else None),
                    "share": round(share, 3), "asset": asset_id(c.get("img", "")), "img": (c.get("img") or "")[:300],
                    "label": sl.get("label", ""), "unit": f"{p['domain']}|{p['kind']}|{plc}|{fmt}|{p['session'].split('_')[0]}",
                    "landing_type": land.get("type", ""), "landing_title": land.get("og_title") or land.get("title", ""),
                    "offer": {k: land.get(k) for k in ("installment", "free_shipping", "countdown", "gamified", "voucher", "discount", "months", "no_prepay", "min_buy") if land.get(k)},
                }
                if not o["adv_domain"] and utm.get("utm_campaign", "").startswith("adv_"):
                    o["adv_hint"] = "yn:" + utm["utm_campaign"].split("_")[1]   # Yektanet advertiser id
                o["campaign_types"] = campaign_types(o, land)
                o["category"] = ad_category(" ".join([o["title"], o["landing_title"], land.get("h1", ""), " ".join(utm.values())]), o["vertical"])
                obs.append(o)
        # reportage + push as page-level observations
        for rp in p.get("reportage", [])[:5]:
            obs.append({"run": run_id, "domain": p["domain"], "session": p["session"], "page": p["kind"], "network": "direct",
                        "source": "reportage", "placement": "in_content", "format": "reportage", "size": "-", "x": 0, "y": 0,
                        "w": 0, "h": 0, "title": norm_text(rp.get("title", ""))[:200], "landing": rp.get("href", ""),
                        "adv_domain": "", "utm": {}, "brand": (brands.by_text(rp.get("title", "")) or {}).get("name", ""),
                        "level": "", "vertical": "", "shot": None, "label": "رپورتاژ", "cta": "", "price": "", "discount": "",
                        "unit": f"{p['domain']}|{p['kind']}|in_content|reportage|{p['session'].split('_')[0]}",
                        "campaign_types": ["native_content"], "landing_type": "", "landing_title": "", "daypart": daypart(run_id), "share": 1, "asset": "",
                        "offer": {}, "category": ad_category(rp.get("title", ""), "other")})
    return obs


def campaign_types(o, land):
    t = " ".join([o["title"], o.get("landing_title", ""), " ".join(o["utm"].values())])
    out = []
    if o["landing"] and any(h in o["landing"] for h in APP_HOSTS) or land.get("type") == "app":
        out.append("app_install")
    if GAMI.search(t) or land.get("gamified"):
        out.append("gamified")
    if INSTALL.search(t) or land.get("installment"):
        out.append("installment")
    if PROMO.search(t) or o["discount"] or land.get("discount"):
        out.append("promo")
    if SEASONAL.search(t):
        out.append("seasonal")
    if land.get("type") == "lead_form" or land.get("lead_form"):
        out.append("lead_gen")
    if re.search(r"retarget|rtg|remarketing|dynamic|dpa", " ".join(o["utm"].values()), re.I):
        out.append("retargeting")
    elif re.search(r"targeted|audience|lookalike|segment", " ".join(o["utm"].values()), re.I):
        out.append("targeted")
    if (o["price"] or land.get("type") == "product") and "retargeting" not in out:
        out.append("product")
    if land.get("type") == "campaign" and not out:
        out.append("campaign_landing")
    if o["format"] in ("native", "reportage") and not out:
        out.append("native_content")
    if not out and o["landing"] and land.get("type") in ("home", "") and not o["discount"]:
        out.append("brand")
    return out or ["unknown"]
