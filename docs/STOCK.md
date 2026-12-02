# Rangoli Stock: the shop's phone app

`https://www.rangoli-boutique.com/stock` is the stock app for the shop phone. It
opens like a website, can be added to the home screen, and keeps working with
no signal: sales and scans are saved on the phone and sent when it is back
online.

| Screen | What it does |
|---|---|
| Home | Sold today, stock at cost, what needs attention, today's sales |
| Add stock | Photo of a supplier bill → Gemini reads the lines → check, set the tag name, price and sizes → save. Each piece gets a code like `D-1020-3` |
| Print tags | Preview the 50 × 25 mm tag and send tags to the shop laptop |
| Sell | Scan tags (Bluetooth scanner, camera or typing), change a price, take the WhatsApp number and payment, complete the sale. The customer gets a GST bill link on WhatsApp |
| Exhibition | Create a show with its stall fee, scan pieces out and back, see sales, cost and what is left after the fee. Closing a show marks unreturned pieces missing |
| Count stock | Scan one rack. Pieces not found are marked missing; pieces found here but listed elsewhere move here |
| Website photos | Designs in stock without a photo. A design goes on the website once it has a photo and a printed tag |
| Shop settings | Shop name, address, GSTIN and phone for the bill; racks and rooms |

The website follows the pieces: a design shows **Sold** when its last piece is
sold, and its sizes are the sizes still in stock.

## Turning it on (Railway)

Set these on the service that serves www.rangoli-boutique.com (named `worker`
in this project):

| Variable | Value |
|---|---|
| `STOCK_PASSWORD` | The shop password for the phone and the laptop. Changing it signs every device out. |
| `GEMINI_API_KEY` | Already used for AI photos; also reads supplier bills. Without it, bills are typed in. |
| `GEMINI_BILL_MODEL` | Optional. Defaults to `gemini-2.5-flash`. |

Deploying runs `flask db upgrade`, which adds the stock tables
(migration `d4e5f6a7b8c9`). Nothing changes for existing products.

## On the phone

1. Open `www.rangoli-boutique.com/stock` and sign in with the shop password.
2. Add it to the home screen (Share → Add to Home Screen on iPhone; ⋮ → Add to
   Home screen on Android).
3. Pair the Bluetooth barcode scanner in keyboard (HID) mode. Scans work on
   every screen without tapping a box first.
4. Shop settings: fill in the address and GSTIN so they appear on bills.

## On the shop laptop

1. Install the label printer's driver and set the paper to 50 × 25 mm.
2. Open `www.rangoli-boutique.com/stock/print`, sign in, and leave it open.
3. When tags arrive, press **Print**: margins none, scale 100%.
4. To print without the print window, start Chrome with `--kiosk-printing`, make
   the label printer the default printer and tick **Print new tags automatically**.

## The owner's dashboard

`www.rangoli-boutique.com/stock/dashboard`, signed in with the same shop
password, is for the laptop (it also works on a phone).

| Tab | What it shows |
|---|---|
| Overview | For the chosen month: profit, sales, stock at cost at the start and end of the month, pieces unsold for 90+ days, how the profit adds up, GST on sales split 5% / 18% less the credit from that month's supplier bills, the oldest unsold pieces, suppliers and where the sales came from |
| Pieces | Every piece, searchable by code, name, supplier or size, filtered by status and place |
| Suppliers | Per supplier: bills, pieces bought and sold, what was paid and the margin on what sold |
| Exhibitions | Per show: pieces taken, sold, still out or missing, sales, stall fee and what is left after the fee |
| Customers | Customers by WhatsApp number: bills, pieces, spend, first and last bill |

- Staff and rent are not in the app, so each month's **Staff and tailoring**
  and **Rent, electricity, other** are typed in on the Overview. Until both
  are added, the profit says "so far".
- A show's stall fee counts in the month it starts.
- GST credit counts only supplier bills added in the app, by bill date.
- **Sales for the accountant (CSV)** lists each piece sold that month with its
  bill number, HSN, GST rate, value before GST and GST. **Purchase bills (CSV)**
  lists that month's supplier bills with GSTIN, value and GST.
- Stock on a past day is worked out from when each piece was received, sold or
  marked missing.

## How the pieces fit

- `stock_pieces`: one row per physical piece, with its code, size, cost
  before GST, price with GST, status (`IN_STOCK`, `SOLD`, `MISSING`) and place.
- `stock_sales` and `stock_sale_items`: each sale with its bill number
  (`RB/26-27/0001`, numbered per financial year) and the GST on each piece:
  5% when the piece is ₹2,500 or less before GST, 18% above.
- `stock_moves`: every change of place or status.
- `stock_ops`: each change from the phone, applied once. A resend after a lost
  reply returns the first result instead of making a second sale.
- The API is under `/stock/api/` and needs the signed-in shop session plus an
  `X-Stock-App: 1` header on writes. The bill page `/bill/<token>` is public
  with an unguessable token.

Tests: `.venv/bin/python -m pytest tests/test_stock.py tests/test_stock_reports.py`.
