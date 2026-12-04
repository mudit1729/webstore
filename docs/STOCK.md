# Rangoli Stock: the shop's phone app

`https://www.rangoli-boutique.com/stock` is the stock app for the shop phone. It
opens like a website, can be added to the home screen, and keeps working with
no signal: sales and scans are saved on the phone and sent when it is back
online.

The app has three views, switched at the top of every screen:

| View | Who | What it does |
|---|---|---|
| **Stock in** (mehendi green) | Workers | 1. Photo of a supplier bill → Gemini reads the items. 2. Check each item: the tag name, cost, price and sizes. **MU 50%**, **MU 100%** and **MU 200%** set the selling price to the cost plus that markup, rounded up to ₹100. Every piece needs a size (Free size if it has none), because the size prints on the tag. Pick the supplier from the shop's list (the name read from the bill is picked already, and "Someone else" adds a new one). Stock in doesn't ask where the pieces go: they start on the shop's first rack, and a stock count moves them. 3. Print the tags (40 × 30 mm, or 50 × 25 mm) on a Bluetooth label printer, or send them to the shop laptop. Each piece gets a code like `D-1020-3`. Website photos are also here |
| **Sale** (kumkum red) | Workers | Pick where the sale happens: **Home**, or an exhibition that is on now (a new show is added in Master). Scan tags (Bluetooth scanner, camera or typing), change a price, take the customer's name, WhatsApp number and payment (name and number are optional), complete the sale. The number starts at +91; NRI customers' numbers take their country code (+1, +44, +971, +65, +61). The WhatsApp message is the bill itself: a greeting by name, the bill number and date, each piece with its size and price, the total and how it was paid. It leaves out GST and the link to the GST bill page (staff can still open that page from the sale). **Exchange**, next to Sale: scan a piece the customer brought back and its bill opens (or type the bill number, their number or name), tick what came back, scan what they take instead. The exchange gets its own bill number; the customer pays the difference by card, Google Pay or cash, or gets it back in cash or Google Pay, or it is an even exchange. No time limit. Pieces that come back go back into stock where the exchange happened |
| **Master** (neel blue) | Owner only | Today's sales, stock at cost and margin; inventory search; exhibitions (stall fee, pieces out and back, what is left after the fee; closing a show marks unreturned pieces missing); count stock (pieces not found on a rack are marked missing, pieces found there move there; pieces that reached the rack after the count began are left alone); profit and GST on the laptop dashboard; shop settings (name, address, GSTIN, racks and rooms) |

**Suppliers.** The 14 suppliers on the shop's FY 2026-27 purchase sheet
(Apr–Oct 2026) are loaded by migration `e5f6a7b8c9d0`, with their GSTINs and
last bill dates. The Stock in picker lists the six with the latest bill, counting
both bills saved in the app and the sheet's dates. A bill read from a photo, or
saved, lands on the shop's supplier when the name matches, else when the GSTIN
matches, else when the name matches once "M/S", anything in brackets and
"Pvt. Ltd." are set aside. So "K.C. DESIGNER SUITS (A Unit of Abhilasha
Creation Pvt. Ltd.)" is K.C. Designer Suits, not a new supplier. The shop's
own GSTIN is never taken as a supplier's.

The look is plain and quiet: white screens with thin grey lines, and colour
only on the view's tab and its main button (green for Stock in, red for Sale
and Exchange, blue for Master), so anyone can tell from across the counter which
view a phone is in. Phones set to dark mode get a dark version. The type is
Anek Latin; piece codes are set narrow and totals wide.

Master asks for the **owner password** and locks again after 10 minutes
without use, or as soon as the phone goes back to Stock in or Sale. Workers never
get costs, margins or stall fees on their phone; the server leaves them out.
Counts and moves queued while Master was unlocked still save later (for example
at a venue with no signal), for up to 7 days.

The website follows the pieces: a design shows **Sold** when its last piece is
sold, and its sizes are the sizes still in stock.

## Turning it on (Railway)

Set these on the service that serves www.rangoli-boutique.com (named `worker`
in this project):

| Variable | Value |
|---|---|
| `STOCK_PASSWORD` | The shop password for the phone and the laptop. Changing it signs every device out. |
| `STOCK_OWNER_PASSWORD` | The owner's second password for Master and the dashboard. It must differ from `STOCK_PASSWORD`. Until it is set, Master stays shut; Stock in and Sale still work. |
| `GEMINI_API_KEY` | Already used for AI photos; also reads supplier bills. Without it, bills are typed in. |
| `GEMINI_BILL_MODEL` | Optional. Defaults to `gemini-4-hydrogen` (Gemini 4 Hydrogen). If Google refuses that model, bills are read with `gemini-2.5-flash` instead. |

Deploying runs `flask db upgrade`, which adds the stock tables
(migration `d4e5f6a7b8c9`). Nothing changes for existing products.

## On the phone

1. Open `www.rangoli-boutique.com/stock` and sign in with the shop password.
2. Add it to the home screen (Share → Add to Home Screen on iPhone; ⋮ → Add to
   Home screen on Android).
3. Pair the Bluetooth barcode scanner in keyboard (HID) mode. Scans work on
   every screen without tapping a box first.
4. Without a scanner, tap the camera button beside the scan box and hold the
   tag's barcode inside the white frame, a hand's length from the phone. Chrome
   on Android reads it with the phone's own barcode reader; iPhones use the
   app's (`scan.js`), which also works with no signal.
5. Shop settings (in Master): fill in the address and GSTIN so they appear on
   bills.

## Printing tags from the phone (Bluetooth)

Stock in's last step prints straight to a Bluetooth Low Energy label printer:
the shop's **Phomemo M110** (it shows up as `M110-…`), or any label printer
that understands TSPL (most cheap 2-inch thermal label printers do).

- **Printer settings** on the tags screen: **Label size** is 40 × 30 mm (the
  shop's rolls) or 50 × 25 mm. **Printer make** is worked out from the
  printer's name: Phomemo printers (M110, M220…) get Phomemo's own commands,
  everything else gets TSPL. The 40 × 30 mm tag has RANGOLI, the shop's
  phone (75691 78501) and Instagram (rangoli.poonam) on top, then the
  barcode, the name on one line, and the price and size
  in a black band. A piece saved before sizes were required gets an empty
  box there to write the size in.
- A Phomemo printer talks to one device at a time. Close the Phomemo app on
  any phone before connecting from Rangoli Stock.
- If a Phomemo printer ever stops printing and its light says it is waiting
  for data, switch it off and on: it is holding half a tag.
- **Android:** use Chrome. Tap **Connect** on the tags screen and pick the
  printer; the phone remembers it.
- **Mac or PC:** Chrome works too; no pairing in the computer's Bluetooth
  settings is needed.
- **iPhone:** Safari and Chrome on iPhone have no Web Bluetooth. Open the app
  in the free **Bluefy** browser instead, or use **Send to the shop laptop**.
- Use **Print a test tag** first. If the tag comes out black, tick **Flip the
  colours**; if it prints upside down, tick **Turn tags around**; if it is faint,
  raise **Darkness**. A 300 dpi printer needs **Printer resolution** changed.
- After printing, the phone asks whether every tag came out right. Only a
  **Yes** marks the tags printed, which is what puts a design on the website
  (once it also has a photo).

## On the shop laptop

The laptop print station is the fallback when there is no Bluetooth printer.

1. Install the label printer's driver and set the paper to 50 × 25 mm.
2. Open `www.rangoli-boutique.com/stock/print`, sign in, and leave it open.
3. When tags arrive, press **Print**: margins none, scale 100%.
4. To print without the print window, start Chrome with `--kiosk-printing`, make
   the label printer the default printer and tick **Print new tags automatically**.

## The owner's dashboard

`www.rangoli-boutique.com/stock/dashboard` is part of Master: after the shop
password it asks for the owner password, and it locks again after 10 minutes
without use or with the **Lock** button. It is made for the laptop and also
works on a phone.

| Tab | What it shows |
|---|---|
| Overview | For the chosen month: profit, sales (with how many were exchanges), stock at cost at the start and end of the month, pieces unsold for 90+ days, how the profit adds up, GST on sales split 5% / 18% less the credit from that month's supplier bills, the oldest unsold pieces, suppliers and where the sales came from |
| Pieces | Every piece, searchable by code, name, supplier or size, filtered by status and place |
| Suppliers | Per supplier: bills, pieces bought and sold, what was paid and the margin on what sold |
| Exhibitions | Per show: pieces taken, sold, still out or missing, sales, stall fee and what is left after the fee |
| Customers | Customers by WhatsApp number (with the country code for numbers from abroad): the name given at their latest sale, bills, pieces, spend, first and last bill |

- Staff and rent are not in the app, so each month's **Staff and tailoring**
  and **Rent, electricity, other** are typed in on the Overview. Until both
  are added, the profit says "so far".
- A show's stall fee counts in the month it starts.
- GST credit counts only supplier bills added in the app, by bill date.
- **Sales for the accountant (CSV)** lists each piece sold that month with its
  bill number, HSN, GST rate, value before GST and GST. **Purchase bills (CSV)**
  lists that month's supplier bills with GSTIN, value and GST.
- Stock on a past day is worked out from when each piece was received, sold,
  brought back or marked missing.
- An exchange is not counted as a new bill: a piece brought back takes one off
  the pieces sold and its price off the sales.
- A bill added long after its stock arrived can carry the day it arrived
  (`received_on` on `POST /stock/api/bills`, between the bill date and today).
  The pieces then count as stock from that day, and the month list goes back
  to the earliest supplier bill.

## How the pieces fit

- `stock_pieces`: one row per physical piece, with its code, size, cost
  before GST, price with GST, status (`IN_STOCK`, `SOLD`, `MISSING`) and place.
- `stock_sales` and `stock_sale_items`: each sale with the customer's name and
  WhatsApp number (both may be empty), its bill number
  (`RB/26-27/0001`, numbered per financial year) and the GST on each piece:
  5% when the piece is ₹2,500 or less before GST, 18% above.
- Exchanges (migration `a7b8c9d0e1f2`): an exchange is a new sale with
  `exchange_of_id` pointing at the earlier bill. Each piece brought back is a
  line with a negative amount and `returned_item_id` pointing at the line it
  undoes (unique, so a piece is exchanged once per sale). The payment is
  `EVEN` when nothing changes hands. `GET /stock/api/sales/find?q=` finds a bill
  by a piece code, bill number, phone number or name, without costs.
- Phone numbers are stored with their country code, digits only
  (`919876543210`, `14155550123`). Ten digits on their own are Indian.
- `stock_moves`: every change of place or status (`RETURNED` for a piece
  brought back in an exchange).
- `stock_ops`: each change from the phone, applied once. A resend after a lost
  reply returns the first result instead of making a second sale. Saving a
  supplier bill works the same way, so a second tap or a retry never makes the
  pieces twice.
- Bill numbers are taken one sale at a time (a Postgres advisory lock), so two
  phones selling in the same second get consecutive numbers.
- The API is under `/stock/api/` and needs the signed-in shop session plus an
  `X-Stock-App: 1` header on writes. Master's routes (`/stock/api/master`,
  exhibitions, locations, shop settings, reports) also need the owner unlock
  and answer `403 owner_locked` without it. The bill page `/bill/<token>` is
  public with an unguessable token.
- `app/static/stock/bt-print.js` draws each tag on a canvas and sends it to
  the printer over Web Bluetooth (Phomemo's commands or a TSPL bitmap).
- `app/static/stock/scan.js` reads tag barcodes (Code 128) from the camera on
  phones whose browser has no `BarcodeDetector`, which is every iPhone. It
  checks lines across the middle of the picture at a few angles, needs the
  check digit and the clear space on both sides, and the app waits for two
  lines (or two pictures in a row) to agree before it takes a code.

Tests: `.venv/bin/python -m pytest tests/ -k stock`.
