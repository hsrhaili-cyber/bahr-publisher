import os, re, io, asyncio, secrets
from urllib.parse import urlsplit, urlunsplit, urlencode, parse_qs
from html import escape
from pathlib import Path
import requests
from PIL import Image, ImageOps
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters

from iherb_engine import fetch_product as iherb
from trendyol_engine import fetch_product as trendyol

CHANNEL = '@bahrtrendyol'
OWNER = int(os.environ['BAHR_OWNER_ID'])


def site(url):
    p = urlsplit(url)
    h = p.hostname or ''

    if p.scheme != 'https' or p.username or p.password:
        raise ValueError('رابط HTTPS مطلوب')

    if h == 'iherb.com' or h.endswith('.iherb.com'):
        return 'iherb'

    if h == 'ty.gl' or h == 'trendyol.com' or h.endswith('.trendyol.com'):
        return 'trendyol'

    raise ValueError('المتجر غير مدعوم')


def iherb_link(url):
    if site(url) != 'iherb':
        raise ValueError('رابط غير صالح')

    p = urlsplit(url)

    if not re.fullmatch(r'/pr/.+/\d+/?', p.path):
        raise ValueError('أرسل رابط المنتج المباشر')

    return urlunsplit((
        'https',
        'sa.iherb.com',
        p.path,
        urlencode({'rcode': 'LKG126'}),
        ''
    ))


def verified_trendyol(url):
    endpoint = os.getenv('T20_RESOLVER_URL')
    token = os.getenv('T20_RESOLVER_TOKEN')

    if not endpoint or not token:
        raise ValueError(
            'تكامل T20 غير مفعّل؛ لم يتم توليد رابط العمولة'
        )

    r = requests.post(
        endpoint,
        json={'source_url': url},
        headers={'Authorization': 'Bearer ' + token},
        timeout=180
    )

    r.raise_for_status()
    d = r.json()

    if (
        d.get('verified') is not True
        or d.get('source_url') != url
        or not d.get('affiliate_url')
        or site(d['affiliate_url']) != 'trendyol'
    ):
        raise ValueError('لم يتم التحقق من العمولة')

    return d['affiliate_url']


def prepare(url):
    s = site(url)

    if s == 'iherb':
        link = iherb_link(url)
        d = iherb(link)

        if not d or not re.search(
            '[\u0600-\u06ff]',
            d.get('title') or ''
        ):
            raise ValueError('لم يتوفر عنوان عربي موثوق')

    else:
        link = verified_trendyol(url)
        d = trendyol(link)

    if not d or not all(
        d.get(k) for k in ('title', 'price', 'image')
    ):
        raise ValueError('بيانات المنتج غير مكتملة')

    d = dict(d, site=s, url=link)

    p = urlsplit(d['image'])
    h = p.hostname or ''

    domains = (
        'images-iherb.com',
        'iherb.com',
        'trendyol.com',
        'trendyolcdn.com',
        'dsmcdn.com'
    )

    if p.scheme != 'https' or not any(
        h == x or h.endswith('.' + x)
        for x in domains
    ):
        raise ValueError('مصدر الصورة غير معتمد')

    with requests.get(
        d['image'],
        timeout=30,
        stream=True,
        allow_redirects=False
    ) as r:

        r.raise_for_status()
        raw = bytearray()

        for chunk in r.iter_content(65536):
            raw.extend(chunk)

            if len(raw) > 15_000_000:
                raise ValueError('الصورة كبيرة')

    im = Image.open(io.BytesIO(raw))
    im.thumbnail((1250, 1080))
    im = im.convert('RGBA')

    frame = Image.open(
        Path(__file__).with_name('frame.png')
    ).convert('RGB')

    frame.paste(
        im,
        (
            (1536 - im.width) // 2,
            230 + (1179 - im.height) // 2
        ),
        im
    )

    out = io.BytesIO()
    frame.save(out, 'JPEG', quality=92)

    d['photo'] = out.getvalue()

    return d


def caption(d):
    title = escape(str(d['title'])[:650])
    price = escape(str(d['price']))

    link = (
        f'🔗 <a href="{escape(d["url"], quote=True)}">'
        'رابط الطلب</a>'
    )

    if d['site'] == 'trendyol':
        return (
            f'🛍️ {title}\n\n'
            f'💰 بــ {price} ريال\n\n'
            f'{link}\n\n'
            '🎟️ كود الخصم: BAHRSA\n\n'
            '#وفر_فلوسك_مع_بحر_ترينديول'
        )

    fields = ''.join(
        f'\n▪️ {label}: {escape(str(d[k])[:80])}'
        for k, label in [
            ('brand', 'الماركة'),
            ('size', 'الكمية / الحجم')
        ]
        if d.get(k)
    )

    return (
        f'🛍️ {title}\n'
        f'{fields}\n\n'
        f'💰 السعر: {price} ريال\n\n'
        '🎟️ كود الخصم: LKG126\n\n'
        f'{link}\n\n'
        '#وفر_فلوسك_مع_بحر_ايهيرب'
    )


def keyboard(d):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                '✏️ تعديل العنوان',
                callback_data='edit:' + d['key']
            )
        ],
        [
            InlineKeyboardButton(
                '🚀 إرسال',
                callback_data='send:' + d['key']
            )
        ]
    ])


def allowed(u):
    return (
        u.effective_user
        and u.effective_user.id == OWNER
        and u.effective_chat.type == 'private'
    )


async def start(u, c):
    if allowed(u):
        await u.message.reply_text(
            'أرسل رابط المنتج من iHerb أو ترينديول.'
        )


async def message(u, c):
    if not allowed(u):
        return

    value = u.message.text.strip()
    d = c.user_data.get('draft')

    if (
        c.user_data.pop('editing', False)
        and d
        and not d.get('sent')
    ):
        d['title'] = value[:650]

        await c.bot.edit_message_caption(
            chat_id=u.effective_chat.id,
            message_id=d['message_id'],
            caption=caption(d),
            parse_mode='HTML',
            reply_markup=keyboard(d)
        )

        return

    await u.message.reply_text('جاري تجهيز العرض…')

    try:
        d = await asyncio.to_thread(prepare, value)
        d['key'] = secrets.token_hex(8)

        m = await u.message.reply_photo(
            d['photo'],
            caption=caption(d),
            parse_mode='HTML',
            reply_markup=keyboard(d)
        )

        d['message_id'] = m.message_id
        c.user_data['draft'] = d

    except Exception as e:
        await u.message.reply_text(
            'تعذر التجهيز: ' +
            (
                str(e)
                if isinstance(e, ValueError)
                else 'خطأ في جلب البيانات'
            )
        )


async def callback(u, c):
    q = u.callback_query
    await q.answer()

    if not allowed(u):
        return

    d = c.user_data.get('draft')
    action, key = q.data.split(':', 1)

    if not d or key != d['key'] or d.get('sent'):
        return

    if action == 'edit':
        c.user_data['editing'] = True

        await q.message.reply_text(
            'أرسل العنوان الجديد.'
        )

        return

    if action == 'send':

        if d.get('sending'):
            return

        d['sending'] = True

        try:
            await c.bot.send_photo(
                CHANNEL,
                d['photo'],
                caption=caption(d),
                parse_mode='HTML'
            )

            d['sent'] = True

            await q.edit_message_reply_markup(
                reply_markup=None
            )

            await q.message.reply_text(
                'تم النشر بنجاح'
            )

        except Exception:
            await q.message.reply_text(
                'تعذر تأكيد النشر؛ تحقق من القناة قبل إعادة المحاولة.'
            )

        finally:
            d['sending'] = False


if __name__ == '__main__':

    app = Application.builder().token(
        os.environ['BAHRTI_BOT_TOKEN']
    ).build()

    app.add_handler(
        CommandHandler('start', start)
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            message
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            callback,
            pattern=r'^(edit|send):[a-f0-9]+$'
        )
    )

    app.run_polling(
        allowed_updates=['message', 'callback_query']
    )
