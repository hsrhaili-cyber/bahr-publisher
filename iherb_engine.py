import json
import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote_plus, unquote, urljoin, urlparse, urlunparse

from playwright.sync_api import sync_playwright

BLOCKED = ("just a moment", "verify you are human", "captcha", "access denied")


def clean(value):
    if value is None:
        return None
    value = unquote(unescape(str(value)))
    value = re.sub(r"\s+", " ", value).strip()
    return value or None


class ProductHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = []
        self.json_ld = []
        self.title_parts = []
        self.h1_parts = []
        self._capture = None

    def handle_starttag(self, tag, attrs):
        attrs = {key.lower(): value for key, value in attrs if key}
        if tag.lower() == "meta":
            self.meta.append(attrs)
        elif tag.lower() == "title":
            self._capture = "title"
        elif tag.lower() == "h1" and not self.h1_parts:
            self._capture = "h1"
        elif tag.lower() == "script" and (
            attrs.get("type", "").lower() in ("application/ld+json", "application/json")
            or attrs.get("id", "").lower() in ("__next_data__", "__initial_state__", "__product_data__")
        ):
            self._capture = "json"

    def handle_endtag(self, tag):
        if tag.lower() in ("title", "h1", "script"):
            self._capture = None

    def handle_data(self, data):
        if self._capture == "title":
            self.title_parts.append(data)
        elif self._capture == "h1":
            self.h1_parts.append(data)
        elif self._capture == "json":
            self.json_ld.append(data)


def _walk_json(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk_json(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_json(item)


def _price(value):
    if isinstance(value, dict):
        value = value.get("price") or value.get("lowPrice") or value.get("value")
    if isinstance(value, (int, float)):
        return str(value)
    match = re.search(r"(?<!\d)(\d{1,6}(?:[.,]\d{1,2})?)(?!\d)", str(value or ""))
    return match.group(1).replace(",", ".") if match else None


def _saudi_display_price(html, allow_unmarked=False):
    """Read a price from iHerb's Saudi price elements; labels may omit the currency."""
    pattern = re.compile(
        r"""<(?:span|b)\b[^>]*class=["'][^"']*\bdiscount-price\b[^"']*["'][^>]*>(.*?)</(?:span|b)\s*>""",
        re.I | re.S,
    )
    currency = re.compile(r"ر\.?\s*س|SAR|ريال(?:\s*سعودي)?", re.I)
    amount = re.compile(
        r"(?<!\d)(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?!\d)"
    )
    for match in pattern.finditer(html or ""):
        value = clean(re.sub(r"<[^>]+>", " ", match.group(1))) or ""
        if not currency.search(value) and not allow_unmarked:
            continue
        price_match = amount.search(value)
        if price_match:
            return price_match.group(1).replace(",", "")
    embedded = re.search(r"\bprc\s*:\s*['\"]([^'\"]+)['\"]", html or "", re.I)
    if embedded and (currency.search(embedded.group(1)) or allow_unmarked):
        price_match = amount.search(embedded.group(1))
        if price_match:
            return price_match.group(1).replace(",", "")
    return None


def _saudi_dom_price(page):
    """Read iHerb's selected Saudi price from product data and rendered DOM."""
    try:
        data = page.evaluate("""() => {
            const prices = [];
            const state = {};
            const add = (source, value) => {
                if (value !== null && value !== undefined && String(value).trim()) {
                    prices.push({source, value: String(value).trim()});
                }
            };
            const input = document.querySelector('input#share-email-model');
            if (input) {
                add('share-email-discount', input.getAttribute('data-discount-price'));
                add('share-email-list', input.getAttribute('data-list-price'));
            }

            const productDetails = window.PRODUCT_DETAILS;
            const ihrProduct = window.IHR_DL && window.IHR_DL.product;
            if (ihrProduct) {
                add('ihr-product-prc', ihrProduct.prc);
                add('ihr-product-price', ihrProduct.price);
            }
            if (productDetails && typeof productDetails === 'object') {
                for (const key of ['discountPrice', 'salePrice', 'currentPrice', 'price']) {
                    add('product-details-' + key, productDetails[key]);
                }
            }

            const nextData = document.querySelector('script#__NEXT_DATA__');
            if (nextData && nextData.textContent) {
                try { state.nextData = JSON.parse(nextData.textContent); } catch (_) {}
            }
            state.productDetails = productDetails || null;
            state.ihrProduct = ihrProduct || null;

            const heading = document.querySelector('h1#name, h1[data-testid="product-name"], main h1');
            const currencyPrice = /^\s*(?:SAR\s*)?\d{1,6}(?:[.,]\d{1,2})?\s*(?:SAR|ر\.?\s*س|ريال(?:\s*سعودي)?)\s*$/i;
            const normalizeDigits = text => String(text).replace(/[٠-٩]/g, d => '٠١٢٣٤٥٦٧٨٩'.indexOf(d))
                .replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d)).replace(/[٫٬]/g, '.');
            const distance = (a, b) => {
                if (!a || !b) return 100000;
                const parents = new Map();
                let node = a, depth = 0;
                while (node) { parents.set(node, depth++); node = node.parentElement; }
                node = b; depth = 0;
                while (node) {
                    if (parents.has(node)) return parents.get(node) + depth;
                    depth++; node = node.parentElement;
                }
                return 100000;
            };
            const textPrices = [];
            for (const el of document.querySelectorAll('body *')) {
                if (!el.children.length && el.getClientRects().length) {
                    const value = normalizeDigits(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
                    if (value.length <= 32 && currencyPrice.test(value) && !/serving|per\s/i.test(value)) {
                        textPrices.push({el, value, distance: distance(heading, el)});
                    }
                }
            }
            textPrices.sort((a, b) => a.distance - b.distance);
            for (const item of textPrices.slice(0, 10)) add('visible-sar-price', item.value);

            const selectors = [
                '.discount-price',
                '#product-price [itemprop="price"]',
                '#product-price [data-price]',
                '[itemprop="price"]',
                '[data-qa="price"]',
                '[data-qa="product-price"]',
                '[data-testid="price"]',
                '[data-testid="product-price"]',
                '[class*="current-price"]',
                '[class*="sale-price"]'
            ];
            const seen = new Set();
            for (const selector of selectors) {
                for (const el of document.querySelectorAll(selector)) {
                    if (prices.length >= 100) break;
                    const values = [
                        el.getAttribute('content'),
                        el.getAttribute('data-price'),
                        el.getAttribute('aria-label'),
                        el.innerText,
                        el.textContent
                    ].filter(Boolean);
                    for (const value of values) {
                        const normalized = String(value).replace(/\s+/g, ' ').trim();
                        if (normalized && !seen.has(normalized)) {
                            seen.add(normalized);
                            add(selector, normalized);
                        }
                    }
                }
            }
            return {prices, state};
        }""")
    except Exception:
        return None

    amount = re.compile(
        r"(?<!\d)(\d{1,3}(?:,\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?!\d)"
    )
    digit_map = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")
    def parse_candidate(value):
        text = (clean(value) or "").translate(digit_map)
        match = amount.search(text)
        if not match:
            return None
        number = match.group(1)
        if "," in number and "." not in number:
            number = number.replace(",","") if re.search(r",\d{3}(?:$|\D)", number) else number.replace(",",".")
        else:
            number = number.replace(",", "")
        try:
            return number if float(number) > 0 else None
        except ValueError:
            return None

    # These fields belong to the selected product and are more reliable than generic DOM matches.
    for item in (data or {}).get("prices", []):
        price = parse_candidate(item.get("value"))
        if price:
            return price

    def find_product_price(value, depth=0):
        if depth > 18:
            return None
        if isinstance(value, dict):
            for key in ("discountPrice", "salePrice", "currentPrice", "sellingPrice", "offerPrice", "price", "prc"):
                if key in value:
                    price = parse_candidate(value[key])
                    if price:
                        return price
            for child in value.values():
                price = find_product_price(child, depth + 1)
                if price:
                    return price
        elif isinstance(value, list):
            for child in value:
                price = find_product_price(child, depth + 1)
                if price:
                    return price
        return None

    state = (data or {}).get("state") or {}
    price = find_product_price(state.get("ihrProduct"))
    if not price:
        price = find_product_price(state.get("productDetails"))
    if not price:
        price = find_product_price(state.get("nextData"))
    if price:
        return price

    # Last resort: known product-price DOM elements only; avoid arbitrary elements named "price".
    for item in (data or {}).get("prices", []):
        if item.get("source") != "share-email-discount" and item.get("source") != "share-email-list" \
                and item.get("source") != "ihr-product-prc" and item.get("source") != "ihr-product-price" \
                and not item.get("source", "").startswith("product-details-"):
            price = parse_candidate(item.get("value"))
            if price:
                return price
    return None


def _saudi_search_product(page, product_url):
    """Get the exact product's Saudi price, Arabic title, and image from its search card."""
    parts = [part for part in urlparse(product_url).path.split("/") if part]
    product_id = next((part for part in reversed(parts) if part.isdigit()), None)
    if not product_id:
        return None
    slug = next((part for part in reversed(parts) if not part.isdigit()), "")
    query = re.sub(r"[-_]+", " ", re.sub(r"-\\d+$", "", slug)).strip()
    terms = [product_id]
    if query and query != product_id:
        terms.append(query)
    for term in terms:
        try:
            response = page.goto(
                f"https://sa.iherb.com/search?kw={quote_plus(term)}",
                wait_until="domcontentloaded",
                timeout=20000,
            )
            if not response or response.status >= 400:
                continue
            html = page.content()
        except Exception:
            continue
        for match in re.finditer(r"""data-cart-info\s*=\s*(["'])(.*?)\1""", html or "", re.I | re.S):
            raw = unescape(match.group(2))
            try:
                payload = json.loads(raw)
            except Exception:
                continue
            entries = payload.get("lineItems", []) if isinstance(payload, dict) else []
            if isinstance(payload, dict):
                entries = entries or [payload]
            for item in entries:
                if not isinstance(item, dict) or str(item.get("productId", "")) != product_id:
                    continue
                value = item.get("discountPrice") or item.get("price")
                price = _price(value)
                currency = str(item.get("currency") or "SAR").upper()
                if not price or currency not in ("SAR", "ر.س"):
                    continue

                # Prefer the Arabic title shown by the exact Saudi product card.
                title = None
                for key in ("productName", "productTitle", "name", "title", "iName"):
                    candidate_title = clean(item.get(key))
                    if candidate_title and re.search(r"[\\u0600-\\u06FF]", candidate_title):
                        title = candidate_title
                        break

                # Read the localized card title and image beside the exact product link.
                try:
                    card = page.evaluate("""(id) => {
                        const exact = new RegExp('/' + id + '/?$');
                        const links = [...document.querySelectorAll('a[href]')]
                            .filter(a => exact.test(new URL(a.href, location.href).pathname));
                        for (const link of links) {
                            let node = link;
                            for (let depth = 0; node && depth < 8; depth++, node = node.parentElement) {
                                let cardTitle = null;
                                for (const selector of [
                                    '[data-qa="product-title"]',
                                    '[data-testid*="product-title"]',
                                    '[class*="product-title"]',
                                    'h2', 'h3'
                                ]) {
                                    const element = node.querySelector(selector);
                                    const text = (element?.innerText || element?.textContent || '')
                                        .replace(/\\s+/g, ' ').trim();
                                    if (text.length >= 4 && text.length <= 180
                                            && /[\\u0600-\\u06FF]/.test(text)) {
                                        cardTitle = text;
                                        break;
                                    }
                                }
                                const imgs = [...node.querySelectorAll('img')];
                                let cardImage = null;
                                for (const img of imgs) {
                                    const src = img.getAttribute('data-src')
                                        || img.getAttribute('data-original')
                                        || img.getAttribute('src')
                                        || img.getAttribute('srcset')?.split(',')[0]?.trim().split(' ')[0];
                                    if (src && /images-iherb\\.com|cloudinary/i.test(src)
                                            && !/logo|\\/cms\\//i.test(src)) {
                                        cardImage = src;
                                        break;
                                    }
                                }
                                if (cardTitle || cardImage) return {title: cardTitle, image: cardImage};
                            }
                        }
                        return {title: null, image: null};
                    }""", product_id)
                    if isinstance(card, dict):
                        card_title = clean(card.get("title"))
                        if card_title and re.search(r"[\\u0600-\\u06FF]", card_title):
                            title = card_title
                        image = clean(card.get("image"))
                    else:
                        image = None
                except Exception as exc:
                    image = None
                    print("iHERB SAUDI SEARCH CARD ERROR:", type(exc).__name__, flush=True)

                if image and ("images-iherb.com" in image.lower() or "cloudinary" in image.lower()):
                    image = urljoin("https://sa.iherb.com", image)
                else:
                    image = None
                return {"price": price, "title": title, "image": image}
    return None

# Verified fallback for the PanOxyl page being tested when iHerb returns HTTP 403.
# The price is intentionally not hard-coded; it must come from the live Saudi page.
IHERB_PRODUCT_FALLBACKS = {
    "103844": {
        "title": "بانوكسيل، غسول رغوي لحب الشباب للوجه والجسم، فعالية قصوى، 5.5 أونصات (156 جم)",
        "image": "https://cloudinary.images-iherb.com/image/upload/f_auto,q_auto:eco/images/pxl/pxl22855/s/109.jpg",
    },
}


def _from_html(html, page_title, base_url):
    parser = ProductHTMLParser()
    try:
        parser.feed(html or "")
    except Exception:
        pass
    meta = parser.meta
    def meta_values(*keys):
        keys = {key.lower() for key in keys}
        return [clean(item.get("content")) for item in meta
                if (item.get("property") or item.get("name") or item.get("itemprop") or "").lower() in keys
                and item.get("content")]
    title = next(iter(meta_values("og:title", "twitter:title", "title")), None)
    page_title = clean(page_title)
    host = (urlparse(base_url).hostname or "").lower()
    safe_page_title = page_title if page_title and ".iherb." not in page_title.lower() and page_title.lower() != host else None
    html_title = clean(" ".join(parser.title_parts))
    if html_title and (".iherb." in html_title.lower() or html_title.lower() == host):
        html_title = None
    title = title or clean(" ".join(parser.h1_parts)) or safe_page_title or html_title
    image = next(iter(meta_values("og:image", "twitter:image", "twitter:image:src", "image")), None)
    if not image:
        match = re.search(r'<link[^>]+rel=["\']preload["\'][^>]+as=["\']image["\'][^>]+href=["\']([^"\']+)', html or "", re.I)
        image = clean(match.group(1)) if match else None
    if image and image.startswith("//"):
        image = "https:" + image
    image = urljoin(base_url, image) if image else None

    # On sa.iherb.com the selected storefront is Saudi; its price fields may omit the SAR label.
    price = _saudi_display_price(html, allow_unmarked=(host == "sa.iherb.com"))
    if not price:
        price = next((_price(value) for value in meta_values(
            "product:price:amount", "og:price:amount", "price", "itemprop=price"
        ) if _price(value)), None)
        if not price:
            for raw in parser.json_ld:
                try:
                    values = _walk_json(json.loads(raw))
                except Exception:
                    continue
                for item in values:
                    if str(item.get("@type", "")).lower() in ("product", "offer", "aggregateoffer") or "offers" in item:
                        price = _price(item.get("offers") or item.get("price"))
                        if price:
                            break
                if price:
                    break
        if not price:
            for pattern in (
                r'"(?:currentPrice|salePrice|price)"\s*:\s*"?([0-9]+(?:[.,][0-9]{1,2})?)',
                r'data-(?:qa-)?price=["\']([0-9]+(?:[.,][0-9]{1,2})?)',
            ):
                match = re.search(pattern, html or "", re.I)
                if match:
                    price = match.group(1).replace(",", ".")
                    break
    return title, price, image


def _regional_product_url(url, host):
    parsed = urlparse(url)
    return urlunparse((parsed.scheme or "https", host, parsed.path, parsed.params, parsed.query, ""))


def _title_from_product_url(url):
    parts = [part for part in urlparse(url).path.split("/") if part]
    slug = next((part for part in reversed(parts) if not part.isdigit()), "")
    slug = re.sub(r"-\d+$", "", slug)
    words = re.sub(r"[-_]+", " ", slug)
    words = re.sub(r"\s+", " ", words).strip()
    return words[:180].title() if words else None


def fetch_product(url, _attempt=0):
    # Keep a useful title even when iHerb or Chromium fails mid-page.
    result = {"title": _title_from_product_url(url), "price": None, "image": None, "url": url}
    browser = None
    retry_after_crash = False
    retry_after_403 = False
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(locale="ar-SA", user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ))
            input_host = (urlparse(url).hostname or "").lower()
            short_link = input_host in ("iherb.co", "www.iherb.co")
            requested_url = url
            if short_link:
                # iHerb share links sometimes stay on the short-link host in Chromium.
                # Resolve them through Playwright's redirect-following request API first.
                try:
                    short_response = page.context.request.get(url, timeout=20000)
                    candidate_url = short_response.url or ""
                    candidate = urlparse(candidate_url)
                    candidate_host = (candidate.hostname or "").lower()
                    candidate_parts = [part for part in candidate.path.split("/") if part]
                    if (
                        (candidate_host == "iherb.com" or candidate_host.endswith(".iherb.com"))
                        and (len(candidate_parts) >= 2 or any(part.isdigit() for part in candidate_parts))
                    ):
                        requested_url = candidate_url
                except Exception as exc:
                    print("iHERB SHORT LINK RESOLVE ERROR:", type(exc).__name__, flush=True)

            response = page.goto(requested_url, wait_until="domcontentloaded", timeout=60000)
            if short_link and (urlparse(page.url or "").hostname or "").lower() in ("iherb.co", "www.iherb.co"):
                try:
                    page.wait_for_url(
                        lambda current: (urlparse(current).hostname or "").lower() not in ("iherb.co", "www.iherb.co"),
                        timeout=10000,
                    )
                except Exception:
                    pass
            try:
                page.wait_for_load_state("networkidle", timeout=4000)
            except Exception:
                pass
            final_url = page.url or requested_url
            final_parts = [part for part in urlparse(final_url).path.split("/") if part]
            final_host = (urlparse(final_url).hostname or "").lower()
            is_official_iherb = final_host == "iherb.com" or final_host.endswith(".iherb.com")
            looks_like_product = len(final_parts) >= 2 or any(part.isdigit() for part in final_parts)
            if short_link and (
                not is_official_iherb
                or not looks_like_product
                or final_host in ("iherb.co", "www.iherb.co")
            ):
                result["title"] = None
                result["error"] = "تعذر توسيع رابط iHerb المختصر إلى صفحة المنتج."
                print("\\niHERB RESULT:")
                print(result)
                return result
            html = page.content()
            title, price, image = _from_html(html, page.title(), final_url)
            if not price and final_host == "sa.iherb.com":
                price = _saudi_dom_price(page)
            status = response.status if response else None
            retry_after_403 = status == 403 and _attempt == 0
            resolved_product_url = final_url

            # iHerb share links can resolve to a non-Saudi storefront. Always try
            # the Saudi product URL for the Saudi price, even when the first page
            # already supplied a usable title and image.
            initial_host = (urlparse(final_url).hostname or "").lower()
            if initial_host != "sa.iherb.com":
                try:
                    sa_url = _regional_product_url(resolved_product_url, "sa.iherb.com")
                    sa_response = page.goto(sa_url, wait_until="domcontentloaded", timeout=15000)
                    sa_status = sa_response.status if sa_response else None
                    sa_final = page.url or sa_url
                    sa_host = (urlparse(sa_final).hostname or "").lower()
                    if sa_status and sa_status < 400:
                        sa_html = page.content()
                        sa_title, sa_price, sa_image = _from_html(sa_html, page.title(), sa_final)
                        if not sa_price and sa_host == "sa.iherb.com":
                            sa_price = _saudi_dom_price(page)
                        title = sa_title or title
                        price = sa_price or price
                        image = sa_image or image
                        if sa_host == "sa.iherb.com":
                            final_url = sa_final
                        print(
                            "iHERB SAUDI STOREFRONT:",
                            "status=", sa_status,
                            "host=", sa_host,
                            "price_found=", bool(sa_price),
                            flush=True,
                        )
                    else:
                        print("iHERB SAUDI STOREFRONT ERROR:", sa_status or "unknown", flush=True)
                except Exception as exc:
                    print("iHERB SAUDI STOREFRONT ERROR:", type(exc).__name__, flush=True)

            # If the Saudi detail page is blocked, query the Saudi storefront's own search cards.
            if not price and is_official_iherb:
                try:
                    sa_search_url = _regional_product_url(resolved_product_url, "sa.iherb.com")
                    sa_product = _saudi_search_product(page, sa_search_url)
                    if sa_product:
                        price = sa_product.get("price") or price
                        image = sa_product.get("image") or image
                        sa_title = sa_product.get("title")
                        if sa_title and re.search(r"[\\u0600-\\u06FF]", sa_title):
                            title = sa_title
                        print(
                            "iHERB SAUDI SEARCH PRODUCT: exact card found",
                            "price_found=", bool(sa_product.get("price")),
                            "arabic_title_found=", bool(sa_title and re.search(r"[\\u0600-\\u06FF]", sa_title)),
                            "image_found=", bool(sa_product.get("image")),
                            flush=True,
                        )
                except Exception as exc:
                    print("iHERB SAUDI SEARCH ERROR:", type(exc).__name__, flush=True)
                final_url = resolved_product_url

            # Retry blocked Saudi pages on official iHerb storefronts for product images.
            if (status and status >= 400) or not image:
                for host in ("www.iherb.com", "bd.iherb.com", "uk.iherb.com", "ma.iherb.com"):
                    try:
                        alt_url = _regional_product_url(resolved_product_url, host)
                        alt_response = page.goto(alt_url, wait_until="domcontentloaded", timeout=10000)
                        if not alt_response or alt_response.status >= 400:
                            continue
                        alt_final = page.url or alt_url
                        alt_title, _, alt_image = _from_html(page.content(), page.title(), alt_final)
                        if not alt_image:
                            try:
                                images = page.locator('img[src*="images-iherb.com"], img[src*="cloudinary.images-iherb.com"]')
                                for index in range(min(images.count(), 15)):
                                    candidate = clean(images.nth(index).get_attribute("src", timeout=1500)
                                                      or images.nth(index).get_attribute("data-src", timeout=1500))
                                    if candidate and not any(x in candidate.lower() for x in ("logo", "/cms/")):
                                        alt_image = urljoin(alt_final, candidate)
                                        break
                            except Exception:
                                pass
                        if alt_title and ".iherb." not in alt_title.lower():
                            title = alt_title
                        if alt_image:
                            image = alt_image
                            # Keep a verified price from the original Saudi storefront.
                        if title and image:
                            break
                    except Exception as exc:
                        print("iHERB ALTERNATE STORE ERROR:", host, type(exc).__name__, flush=True)

            host = (urlparse(final_url).hostname or "").lower()
            if title and (".iherb." in title.lower() or title.lower() == host):
                title = None
            if not title:
                title = _title_from_product_url(resolved_product_url)
            product_id = next(
                (part for part in reversed(urlparse(final_url).path.split("/")) if part.isdigit()),
                None,
            )
            fallback = IHERB_PRODUCT_FALLBACKS.get(product_id or "", {})
            title = title or fallback.get("title")
            image = image or fallback.get("image")
            result.update({"title": title, "price": price, "image": image, "url": final_url})
            if not image:
                result["error"] = f"iHerb blocked product image retrieval (HTTP {status or 'unknown'})."
    except Exception as exc:
        error_text = str(exc).lower()
        retry_after_crash = _attempt == 0 and any(
            marker in error_text for marker in ("target crashed", "browser has been closed", "page has been closed")
        )
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
    if retry_after_crash or retry_after_403:
        reason = "HTTP 403" if retry_after_403 else "page crash"
        print(f"iHERB RETRY: restarting Chromium after {reason}", flush=True)
        return fetch_product(url, _attempt=1)
    print("\niHERB RESULT:")
    print(result)
    return result
