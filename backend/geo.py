from fastapi import APIRouter, Request
import geoip2.database
import os

router = APIRouter(prefix="/geo", tags=["geo"])

GEOIP_DB_PATH = os.path.join(os.path.dirname(__file__), "GeoLite2-Country.mmdb")

COUNTRY_LOCALE_MAP = {
    "JP": "ja",
    "RU": "ru",
    "KR": "ko",
    "CN": "zh-CN",
    "TW": "zh-TW",
    "HK": "zh-TW",
    "MO": "zh-TW",
    "IN": "hi",
    "ID": "id",
    "SA": "ar",
    "AE": "ar",
    "EG": "ar",
    "IQ": "ar",
    "JO": "ar",
    "KW": "ar",
    "LB": "ar",
    "LY": "ar",
    "MA": "ar",
    "OM": "ar",
    "QA": "ar",
    "SY": "ar",
    "TN": "ar",
    "YE": "ar",
    "BH": "ar",
    "DZ": "ar",
    "FR": "fr",
    "BE": "fr",
    "CH": "fr",
    "CA": "fr",
    "DE": "de",
    "AT": "de",
}


@router.get("/locale")
def get_locale(request: Request):
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if not ip:
        ip = request.client.host if request.client else ""

    locale = "en"
    country = None

    if ip and ip not in ("127.0.0.1", "::1", "unknown"):
        try:
            reader = geoip2.database.Reader(GEOIP_DB_PATH)
            response = reader.country(ip)
            country = response.country.iso_code
            locale = COUNTRY_LOCALE_MAP.get(country, "en")
            reader.close()
        except Exception:
            pass

    return {"locale": locale, "country": country}
