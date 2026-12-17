# Business apps

JARVIS works with nine open-source business apps and your online shop (Shopify or WooCommerce). Each one runs on this PC
in Docker (only this PC can reach it, on 127.0.0.1) or in the app's own cloud. **Apps > Business** in the dashboard starts and stops
them, connects them, shows what's inside, and runs any API call by hand. JARVIS uses them through four
tools: `business_apps`, `business_call`, `business_server` and `shop_report`.

| App | What for | Address on this PC | Key to paste |
|---|---|---|---|
| Odoo | Sales, invoices, stock, contacts (ERP) | http://localhost:8069 | API key (My Preferences > Account Security) + database name |
| Twenty | CRM: people, companies, deals, tasks | http://localhost:3020 | API key (Settings > APIs & Webhooks) |
| Akaunting | Accounting: invoices, bills, banking | http://localhost:8070 | your login email + password |
| Chatwoot | One inbox for website chat, email, social | http://localhost:3030 | Access Token (Profile settings) |
| listmonk | Newsletters and mailing lists | http://localhost:9000 | API user + token (Admin > Users > type API) |
| Mautic | Marketing automation | http://localhost:8090 | user + password (turn on API and basic auth first) |
| Postiz | Plan and publish social media posts | http://localhost:4007 | Public API key (Settings) |
| n8n | Automations | http://localhost:5678 | API key (Settings > n8n API) |
| OpenHands | AI software engineer | http://localhost:3000 | none (installed with `uv tool install openhands`) |
| Shopify | Your online shop: orders, products, customers | https://your-shop.myshopify.com (cloud) | Dev Dashboard app: Client ID + Client secret (JARVIS buys a 24-hour token itself), or an older `shpat_` token |
| WooCommerce | Your WordPress shop: orders, products, customers | your shop's https:// address | REST API key (WooCommerce > Settings > Advanced > REST API): Consumer key + Consumer secret |

## Shop dashboard

**Apps > Shop dashboard** puts the numbers in one place, for today, the last 7 or 30 days or this month:
sales (total, orders, average order, new customers, orders waiting to be sent, a column per day),
best sellers, products running low (you pick how few), unpaid invoices with the overdue ones marked,
money in and out and bank balances, the latest orders and open customer chats. It reads from whichever
of Shopify, WooCommerce, Odoo, Akaunting and Chatwoot are connected, adds up the ones in the same
currency, and lists each app with what it could and couldn't read. It only reads, and keeps an answer
for five minutes (Refresh asks again). Ask JARVIS "how did the shop do this week?" for the same in words
(`shop_report`): numbers and product names only, never customer names.

## Your steps (accounts and logins)

1. Once: install Docker Desktop with `scripts\business\install_docker.ps1` (Windows asks you to allow
   it; open Docker Desktop once and accept its terms).
2. Per app: press **Install and start** on Apps > Business. The first start downloads the app.
3. Open it in the browser and make your account there (Akaunting takes the admin login on the Business
   screen instead, used for that one setup and not kept).
4. Make the API key inside the app (where: on each app's card) and paste it on the Business screen.

## How JARVIS decides

- Reading, creating and changing records run at once.
- Deleting (DELETE, Odoo `unlink`, listmonk `.../delete`, Shopify `...Delete`) always asks first.
- In Shopify, refunds, captures, payments and cancellations always ask, whatever you said. In WooCommerce,
  refunds and batch deletes always ask.
- Sending to customers or the public (Chatwoot replies, listmonk campaigns, Postiz posts, Mautic emails,
  Odoo mails/quotes, WooCommerce notes to the customer) runs at once when you asked for it ("reply to Maria...", "publish the post"),
  otherwise it asks.
- The first start of an app (downloads and runs it) runs at once when you asked for it, otherwise it asks.

## Where things live

- `scripts/business/<app>/compose.yml`: the app's Docker setup, from the app's official compose file,
  with every port bound to 127.0.0.1 and no automatic start at boot (start them when needed: 16 GB).
- `data/business/<app>.env`: the app's own database passwords and secrets, made once on this PC.
- `data/connections/<app>.key`: the key you pasted. `data/business.json`: addresses and which apps are installed.
  JARVIS's tools can't read any of these; the keys never pass through the model.

Data stays in Docker volumes named `jarvis-<app>_...`; stopping or updating an app keeps it.
