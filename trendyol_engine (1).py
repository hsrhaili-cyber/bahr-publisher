import json
import hashlib
import re
from urllib.parse import urlsplit
import requests
from bs4 import BeautifulSoup


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/140.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ar-SA,ar;q=0.9,en;q=0.8",
}


def clean_text(text):
    if not text:
        return None
    return re.sub(r"\s+", " ", str(text)).strip()


BRAND_AR = {
    "CATSPY": "كاتسبي",
    "MERRY SEE": "ميري سي",
    "U.S. POLO ASSN.": "يو إس بولو أسن",
    "U.S. POLO ASSN": "يو إس بولو أسن",
    "LUX": "لوكس",
    "GUESS": "جيس",
    "TRENDYOL COLLECTION": "ترينديول كوليكشن",
    "DEFACTO": "ديفاكتو",
    "VENPARA": "فينبارا",
    "NIKE": "نايك",
    "IBRAQ": "إبراق",
    "NYX": "نيكس",
    "NYX PROFESSIONAL MAKEUP": "نيكس بروفيشنال ميك أب",
}

def _arabize_brand(raw):
    """Known brands first; conservative transliteration for an unknown leading Latin brand."""
    if not raw:
        return ""
    key = clean_text(raw).upper()
    if key in BRAND_AR:
        return BRAND_AR[key]
    table = {
        "a":"ا","b":"ب","c":"ك","d":"د","e":"ي","f":"ف","g":"ج","h":"ه","i":"ي",
        "j":"ج","k":"ك","l":"ل","m":"م","n":"ن","o":"و","p":"ب","q":"ك","r":"ر",
        "s":"س","t":"ت","u":"و","v":"ف","w":"و","x":"كس","y":"ي","z":"ز",
    }
    out = []
    for ch in raw.lower():
        if ch.isalpha():
            out.append(table.get(ch, ch))
        elif ch in " .&-":
            out.append(" ")
    return clean_text("".join(out))


def _arabize_latin_chunks(text):
    """Arabicize Latin brand/name chunks anywhere in a title, without a per-product list."""
    def repl(m):
        raw = m.group(0).strip()
        upper = raw.upper()
        if upper in BRAND_AR:
            return BRAND_AR[upper]
        # Keep technical units/codes out of transliteration.
        if re.fullmatch(r"(?i)(cm|mm|ml|kg|gb|tb|mah|usb|pd|led|rgb|e27|w|v)", raw):
            return raw
        return _arabize_brand(raw)
    return re.sub(r"[A-Za-z][A-Za-z.&' -]{1,30}", repl, text)


def sales_title(title):
    """Rewrite Trendyol catalog titles into varied, natural marketing headlines."""
    raw = clean_text(title) or ""
    t = re.sub(r"\\s*-\\s*السعر والتقييمات\\s*$", "", raw, flags=re.IGNORECASE)
    t = re.sub(r"\\s*-?\\s*(?:السعر|التقييمات|السعر والتقييمات)\\s*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\\b[A-Z]{1,8}[A-Z0-9_-]{5,}\\b", "", t)
    t = t.replace("ثورة نسائية", "تنورة نسائية").replace("تنوره نسائية", "تنورة نسائية")

    # Arabicize known brands only. Keep official model names in Latin characters.
    for latin, ar in sorted(BRAND_AR.items(), key=lambda x: -len(x[0])):
        t = re.sub(re.escape(latin), ar, t, flags=re.IGNORECASE)

    t = re.sub(r"\\s+", " ", t).strip(" ،,-")
    t = re.sub(r"\\b(?:حذاء|أحذية)\\b", "شوز", t)

    # Extract a concise factual product phrase from the source title.
    parts = [p.strip() for p in re.split(r"[,،;|]", t) if p.strip()]
    core = parts[0] if parts else t
    if len(core) < 32 and len(parts) > 1:
        core = f"{core} {parts[1]}"
    core = re.sub(r"\\s+", " ", core).strip()[:82].rstrip(" ،,-")

    # Natural rewrite for liquid blush titles instead of echoing the catalog text.
    low = raw.lower()
    if any(k in low for k in ("خدود سائل", "بلاشر", "liquid blush", "smart cheek")):
        brand = "جولدن روز" if "golden rose" in low else ""
        shade = ""
        mshade = re.search(r"(?:رقم|درجة)?\\s*(\\d{2,3})\\b", raw)
        if mshade:
            shade = f" درجة {mshade.group(1)}"
        who = f" من {brand}" if brand else ""
        options = [
            f"🌸 لمسة تورّد ناعمة مع بلاشر سائل{who}{shade}",
            f"✨ خدود بلون حيوي ولمسة خفيفة مع بلاشر سائل{who}{shade}",
            f"💗 كمّلي مكياجك بلمسة طبيعية مع بلاشر سائل{who}{shade}",
        ]
        idx = int(hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8], 16) % len(options)
        return clean_text(options[idx])[:120]

    # Product-aware creative hooks. Selection is stable per title, but varies by product.
    groups = [
        (("شوز","سنيكر","رياضي","جزمة"), [
            "👟 خفة وراحة في كل خطوة مع {core}",
            "🔥 كمّل إطلالتك بخطوات أريح مع {core}",
            "✨ للدوام والمشاوير.. {core} يجمع الراحة والستايل",
        ]),
        (("لباد","مرتبة","مفرش","سرير","وسادة","مخدة"), [
            "☁️ نوم أريح يبدأ من هنا.. {core}",
            "🛏️ دلّل راحتك كل ليلة مع {core}",
            "✨ لمسة راحة تغيّر نومك.. {core}",
        ]),
        (("برايمر","مكياج","روج","ماسكارا","فاونديشن","كونسيلر","خدود","بلاشر","blush"), [
            "✨ كمّلي لمسة مكياجك مع {core}",
            "💄 لمسة صغيرة تفرق في إطلالتك.. {core}",
            "✨ لمكياج مرتب من البداية.. {core}",
        ]),
        (("عطر","عطور","برفان"), [
            "🌸 خلي عطرك يحكي عنك مع {core}",
            "✨ لمسة عطرية تكمل حضورك.. {core}",
            "🎁 لنفسك أو كهدية.. {core}",
        ]),
        (("تنورة","فستان","قميص","بلوزة","بنطلون","عباية","تيشيرت","طقم"), [
            "✨ إطلالة مرتبة تبدأ مع {core}",
            "🛍️ قطعة سهلة التنسيق تستاهل مكان في دولابك.. {core}",
            "👌 للطلعات واليوميات.. {core}",
        ]),
        (("حقيبة","شنطة"), [
            "👜 رتّبي يومك بأناقة مع {core}",
            "✨ عملية وكشخة في نفس الوقت.. {core}",
            "🛍️ شنطة تكمل إطلالتك وتخدم يومك.. {core}",
        ]),
        (("مصباح","إضاءة","لمبة"), [
            "💡 غيّر أجواء المكان بلمسة واحدة مع {core}",
            "✨ إضاءة أجمل وراحة أكثر مع {core}",
            "🏠 لمسة بسيطة تغيّر جو البيت.. {core}",
        ]),
        (("سماعة","سماعات"), [
            "🎧 خذ صوتك معك وين ما رحت.. {core}",
            "🔥 للصوت والمكالمات اليومية.. {core}",
            "🎶 استمتع بتفاصيل أكثر مع {core}",
        ]),
        (("كريم","مرطب","غسول","شامبو","سيروم"), [
            "✨ خله جزء من روتينك اليومي.. {core}",
            "🧴 عناية أسهل تبدأ مع {core}",
            "💫 دلّل روتينك اليومي مع {core}",
        ]),
    ]

    candidates = None
    for keys, templates in groups:
        if any(k in t for k in keys):
            candidates = templates
            break

    if not candidates:
        candidates = [
            "🔥 يستاهل يكون ضمن اختياراتك.. {core}",
            "✨ لفتنا هذا المنتج.. {core}",
            "🛍️ خيار جميل لاحتياجك اليومي.. {core}",
        ]

    idx = int(hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8], 16) % len(candidates)
    result = candidates[idx].format(core=core)
    return clean_text(result)[:120].rstrip(" ،,-")

def clean_price(value):
    if not value:
        return None

    match = re.search(r"[\d,]+(?:\.\d+)?", str(value))
    if not match:
        return None

    return match.group(0).replace(",", "")


def fetch_product(url):
    try:
        session = requests.Session()

        response = session.get(
            url,
            headers=HEADERS,
            timeout=20,
            allow_redirects=True,
        )

        print("STATUS:", response.status_code)
        print("FINAL URL:", response.url)

        if response.status_code != 200:
            return None

        soup = BeautifulSoup(response.text, "html.parser")

        # Stable Trendyol content/product id (digits after -p-).
        product_id = None
        pid_match = re.search(r'-p-(\d+)', response.url)
        if pid_match:
            product_id = pid_match.group(1)

        # Brand storefronts are valid affiliate offers without a product price.
        destination = urlsplit(response.url)
        host = (destination.hostname or "").lower()
        store_match = re.search(r"/(?:magaza|store|boutique)/([^/]+)-m-\d+/?$", destination.path, re.I)
        if not product_id and store_match and (
            host in {"trendyol.sa", "trendyol.com"} or host.endswith((".trendyol.sa", ".trendyol.com"))
        ):
            title_tag = soup.find("meta", property="og:title")
            title = clean_text(title_tag.get("content")) if title_tag else None
            if not title:
                title = store_match.group(1).replace("-", " ").strip().title()
            image_tag = soup.find("meta", property="og:image")
            image = clean_text(image_tag.get("content")) if image_tag else None
            return {
                "id": None, "title": title, "trendyol_product_text": title,
                "price": None, "old_price": None, "discount": None,
                "image": image, "url": url, "final_url": response.url,
                "coupon": "BAHRSA", "rating": None, "review_count": None,
            }

        title = None
        description = None
        price = None
        old_price = None
        image = None
        rating = None
        review_count = None

        # JSON-LD
        for script in soup.find_all(
            "script", attrs={"type": "application/ld+json"}
        ):
            try:
                data = json.loads(script.string or script.get_text())

                items = data if isinstance(data, list) else [data]

                for item in items:
                    if not isinstance(item, dict):
                        continue

                    if item.get("@type") != "Product":
                        continue

                    title = clean_text(item.get("name"))
                    description = item.get("description") or description

                    product_image = item.get("image")
                    if isinstance(product_image, list):
                        image = product_image[0] if product_image else None
                    elif isinstance(product_image, dict):
                        content_url = product_image.get("contentUrl")
                        if isinstance(content_url, list):
                            image = content_url[0] if content_url else None
                        else:
                            image = content_url or product_image.get("url")
                    else:
                        image = product_image

                    agg = item.get("aggregateRating") or {}
                    if isinstance(agg, dict):
                        rating = clean_price(agg.get("ratingValue")) or rating
                        review_count = clean_price(agg.get("reviewCount") or agg.get("ratingCount")) or review_count

                    offers = item.get("offers", {})
                    if isinstance(offers, list):
                        offers = offers[0] if offers else {}

                    if isinstance(offers, dict):
                        price = clean_price(offers.get("price"))

                    break

            except Exception:
                continue

            if title:
                break

        # Free Trendyol storefront hydration/state extraction (no external API).
        def walk_state(node):
            nonlocal price, old_price, rating, review_count
            if isinstance(node, dict):
                def first(*names):
                    for name in names:
                        if name in node and node.get(name) not in (None, '', [], {}):
                            return node.get(name)
                    return None
                current = first('salePrice','sellingPrice','discountedPrice','currentPrice')
                listed = first('listPrice','originalPrice','marketPrice','originalSellingPrice','strikethroughPrice','initialPrice','regularPrice','retailPrice')
                rv = first('averageRating','ratingScore','ratingValue')
                rc = first('totalReviewCount','reviewCount','ratingCount','totalRatingCount','commentCount','reviewsCount')
                cp = clean_price(current.get('value') if isinstance(current,dict) else current)
                lp = clean_price(listed.get('value') if isinstance(listed,dict) else listed)
                if cp and not price: price = cp
                try:
                    if cp and lp and float(lp) > float(cp): old_price = lp
                except (TypeError,ValueError):
                    pass
                if rv and not rating: rating = clean_price(rv)
                if rc and not review_count: review_count = clean_price(rc)
                for value in node.values(): walk_state(value)
            elif isinstance(node,list):
                for value in node: walk_state(value)

        for script in soup.find_all('script'):
            raw=(script.string or script.get_text() or '').strip()
            if not product_id or not raw or product_id not in raw:
                continue
            candidates=[]
            if raw.startswith('{') or raw.startswith('['): candidates.append(raw)
            for candidate in candidates:
                try:
                    walk_state(json.loads(candidate))
                except Exception:
                    pass

        page_text = response.text

        if not rating:
            rating_patterns = (
                r'"(?:averageRating|ratingScore|ratingValue|rate)"\\s*:\\s*"?([0-5](?:[.,]\\d+)?)',
                r'(?:ratingScore|averageRating)\\\\?"?\\s*:\\s*\\\\?"?([0-5](?:[.,]\\d+)?)',
            )
            for pattern in rating_patterns:
                m=re.search(pattern,page_text,re.I)
                if m:
                    rating=clean_price(m.group(1).replace(",","."))
                    if rating: break

        if not review_count:
            review_patterns = (
                r'"(?:totalReviewCount|reviewCount|ratingCount|totalRatingCount|commentCount|reviewsCount)"\\s*:\\s*"?([0-9][0-9.,]*)',
                r'(?:reviewCount|ratingCount|commentCount)\\\\?"?\\s*:\\s*\\\\?"?([0-9][0-9.,]*)',
            )
            for pattern in review_patterns:
                m=re.search(pattern,page_text,re.I)
                if m:
                    review_count=clean_price(m.group(1).replace(",",""))
                    if review_count: break

        # Visible Turkish/Arabic labels are a last-resort fallback.
        visible=clean_text(BeautifulSoup(page_text,"html.parser").get_text(" ",strip=True)) or ""
        if not rating:
            m=re.search(r'(?:التقييم|Puan|Rating)\\s*[:：]?\\s*([0-5](?:[.,]\\d+)?)',visible,re.I)
            if m: rating=clean_price(m.group(1).replace(",","."))
        if not review_count:
            m=re.search(r'([0-9][0-9.,]*)\\s*(?:تقييم|تقييمات|değerlendirme|yorum)',visible,re.I)
            if m: review_count=clean_price(m.group(1).replace(",",""))

        # تطبيع الصورة إلى رابط واحد صالح لتيليجرام
        if isinstance(image, dict):
            content_url = image.get("contentUrl")
            if isinstance(content_url, list):
                image = content_url[0] if content_url else None
            else:
                image = content_url or image.get("url")
        elif isinstance(image, list):
            image = image[0] if image else None

        # fallback: Open Graph
        if not title:
            tag = soup.find("meta", property="og:title")
            if tag:
                title = clean_text(tag.get("content"))

        if not image:
            tag = soup.find("meta", property="og:image")
            if tag:
                image = clean_text(tag.get("content"))

        # Generic cleanup for every Trendyol product title.
        if not description:
            tag = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "description"})
            if tag:
                description = tag.get("content")
        description = BeautifulSoup(str(description or ""), "html.parser").get_text(" ", strip=True)
        if title:
            title = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", title)
            title = re.sub(r"(?<![A-Za-z0-9])[A-Z0-9_-]{8,}(?![A-Za-z0-9])", "", title)
            title = re.sub(r"(?:\s*[-–—,:،|]?\s*)?(?:السعر\s*(?:و)?\s*التقييمات|السعر\s+والتقييمات|السعر|والتقييمات|التقييمات)\s*$", "", title, flags=re.I)
            title = re.sub(r"\s+", " ", title).strip(" ،,-–—:|")

        # استخراج الصورة الرئيسية من preload
        if not image:
            preload_image = soup.find(
                "link",
                attrs={"rel": "preload", "as": "image"},
            )
            if preload_image:
                image = clean_text(preload_image.get("href"))

        # استخراج صورة Trendyol من مصادر إضافية بدون تغيير الرابط الأصلي
        if not image:
            image_meta_candidates = [
                ("meta", {"property": "og:image:secure_url"}),
                ("meta", {"name": "twitter:image"}),
                ("meta", {"name": "twitter:image:src"}),
                ("meta", {"itemprop": "image"}),
            ]

            for tag_name, attrs in image_meta_candidates:
                tag = soup.find(tag_name, attrs=attrs)
                if tag:
                    image = clean_text(tag.get("content"))
                    if image:
                        break

        if not image:
            image_patterns = [
                r'"imageUrl"\s*:\s*"([^"]+)"',
                r'"image"\s*:\s*"((?:https?:)?\\?/\\?/[^"]+)"',
                r'"url"\s*:\s*"(https?:\\?/\\?/[^"]+\.(?:jpg|jpeg|png|webp)[^"]*)"',
            ]

            for pattern in image_patterns:
                match = re.search(pattern, response.text, re.IGNORECASE)
                if match:
                    image = match.group(1)
                    image = image.replace(r"\/", "/").replace(r"\u0026", "&")
                    if image.startswith("//"):
                        image = "https:" + image
                    break

        if image:
            image = clean_text(image)
            if image and image.startswith("//"):
                image = "https:" + image

        # استخراج السعر من بيانات الصفحة
        if not price:
            price_match = re.search(
                r'"price"\s*:\s*"([0-9]+(?:\.[0-9]+)?)"',
                response.text,
            )
            if price_match:
                price = price_match.group(1)

        # Trendyol original/list price: accept only a value greater than current sale price.
        if not old_price and price:
            keys = r'(?:listPrice|originalPrice|marketPrice|strikethroughPrice|originalSellingPrice)'
            for m in re.finditer(keys + r'[^0-9]{0,120}([0-9]+(?:[.,][0-9]+)?)', response.text, re.I):
                candidate = clean_price(m.group(1).replace(',', '.'))
                try:
                    if candidate and float(candidate) > float(price):
                        old_price = candidate
                        break
                except (TypeError, ValueError):
                    pass

        # Escaped hydration payloads used by the storefront can hide the list price.
        # Search only known price-field names and still require old > current.
        if not old_price and price:
            price_blob = response.text.replace('\\\"', '"').replace('\\/', '/')
            old_keys = ('listPrice','originalPrice','marketPrice','strikethroughPrice',
                        'originalSellingPrice','initialPrice','regularPrice','retailPrice')
            for key in old_keys:
                patterns = (
                    r'"' + re.escape(key) + r'"\\s*:\\s*(?:{"value"\\s*:\\s*)?"?([0-9]+(?:[.,][0-9]+)?)',
                    re.escape(key) + r'[^0-9]{0,80}([0-9]+(?:[.,][0-9]+)?)',
                )
                for pattern in patterns:
                    m = re.search(pattern, price_blob, re.I)
                    if not m:
                        continue
                    candidate = clean_price(m.group(1).replace(',', '.'))
                    try:
                        if candidate and float(candidate) > float(price):
                            old_price = candidate
                            break
                    except (TypeError, ValueError):
                        pass
                if old_price:
                    break

        if not old_price and price:
            for selector in ('.prc-org', "[data-testid='price-original-price']", "[class*='original-price']", "[class*='old-price']", 'del', 's'):
                element = soup.select_one(selector)
                if not element:
                    continue
                candidate = clean_price(element.get_text(' ', strip=True))
                try:
                    if candidate and float(candidate) > float(price):
                        old_price = candidate
                        break
                except (TypeError, ValueError):
                    continue

        # fallback للسعر
        if not price:
            price_selectors = [
                ".prc-dsc",
                ".discounted",
                ".prc-slg",
                "[data-testid='price-current-price']",
            ]

            for selector in price_selectors:
                element = soup.select_one(selector)
                if element:
                    price = clean_price(element.get_text(" ", strip=True))
                    if price:
                        break

        discount = None
        try:
            if price and old_price and float(old_price) > float(price):
                discount = round((float(old_price) - float(price)) / float(old_price) * 100)
            else:
                old_price = None
        except (TypeError, ValueError, ZeroDivisionError):
            old_price = None

        result = {
            "id": product_id,
            "title": title,
            "trendyol_product_text": "\n\n".join(part for part in (title, description) if part),
            "price": price,
            "old_price": old_price,
            "discount": discount,
            "image": image,
            "url": url,
            "final_url": response.url,
            "coupon": "BAHRSA",
            "rating": rating,
            "review_count": review_count,
        }

        print("\nTRENDYOL RESULT:")
        print(result)

        return result

    except Exception as error:
        print("TRENDYOL ERROR:", error)
        return None

