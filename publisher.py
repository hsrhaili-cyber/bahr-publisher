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
CHANNEL='@bahrtrendyol'
OWNER=int(os.environ['BAHR_OWNER_ID'])
