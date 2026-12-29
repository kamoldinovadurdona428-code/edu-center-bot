# O‘quv Markazi Telegram Boti (Demo / Tayyor shablon)

Mijozlarga tez moslab sotish uchun tayyor Telegram bot. Barcha kurslar, narxlar, manzil va FAQ ma’lumotlari `data.json` faylida joylashgan — yangi mijozga moslash 2 daqiqa oladi.

## 1. Ishga tushirish

```powershell
cd C:\Users\user\.gemini\antigravity\scratch\edu_center_bot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

`.env` faylini ochib:
- `BOT_TOKEN` — Telegram’dagi `@BotFather` dan olingan token
- `ADMIN_ID` — o‘zingizning Telegram ID (`@userinfobot` orqali bilib olasiz) yoki arizalar tushadigan admin guruh ID

Keyin ishga tushiring:
```powershell
python bot.py
```

## 2. Admin buyruqlari
- `/stats` — jami arizalar soni
- `/leads` — oxirgi 10 ta ariza ro‘yxati

## 3. Mijozga yozish uchun tayyor xabar (Instagram / Telegram DM)
> Assalomu alaykum! Sahifangizni ko‘rib chiqdim. O‘quv markazlar uchun **kurslar, narxlar va bepul sinov darsiga yozilish**ni avtomatlashtiradigan tayyor Telegram bot yasaganman — har bir yangi ariza darhol admin guruhingizga tushadi.
>
> Mana ishlaydigan demo: `@sizning_demo_bot`
>
> Xohlasangiz, 1 kun ichida aynan sizning markazingiz nomi, kurslari va manziliga moslab tayyorlab beraman. Narxi boshlanishiga 350 000 so‘m. Ko‘rib chiqib xabar bersangiz bo‘ladi!
