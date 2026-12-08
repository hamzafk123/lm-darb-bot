# Shop bot (Telegram)

Sells digital products. Buyers pay with **Telegram Stars** (file delivered instantly) or open your **Gumroad** page.

## Render
New → Web Service → repo `lm-darb-bot`, branch `telegram`, **Root Directory = `shop-bot`**
- Build: `pip install -r requirements.txt`
- Start: `gunicorn app:app --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:$PORT`

## Environment
| Key | Value |
|---|---|
| `TELEGRAM_TOKEN` | new bot from @BotFather |
| `ADMIN_IDS` | your Telegram ID |
| `DATABASE_URL` | same Neon URL as LM DARB bot (keeps products and sales) |
| `SHOP_NAME` | shown to buyers |
| `SUPPORT_CONTACT` | e.g. @yourusername (required for payments support) |

## Admin
- Send a PDF with caption: `/add Title | stars | gumroad_url | description`
- More files: caption `/addfile <id>`
- `/products`, `/edit <id> <title|stars|gumroad|description> <value>`, `/hide`, `/show`, `/delete`
- `/sales`, `/refund <user_id> <charge_id>`

Buyers: `/start`, `/mypurchases`, `/paysupport`, `/terms`.
