# Rangoli Team and Rangoli Master: the shop's apps

The shop's stock app lives at two addresses:

- `https://www.rangoli-boutique.com/team` is **Rangoli Team**, for everyone in
  the shop: Purchase and Sale, switched at the top of every screen. It never
  shows Master.
- `https://www.rangoli-boutique.com/master` is **Rangoli Master**, for the
  owner. On a phone it is the seven Master tiles. On a laptop (a wide window with
  a mouse) it moves on to `/master/dashboard`, which has the same seven sections in
  the same order with more room. A dashboard opened in a narrow window goes back
  to the phone layout. `/master?phone` keeps the phone layout on a laptop (to
  pack an exhibition with a USB scanner, say).

Both open like a website, can be added to the home screen as two separate apps,
and keep working with no signal: sales and scans are saved on the phone and sent
when it is back online. The address after `#` is the same on phone and laptop
(`#inventory`, `#piece-D-1001-1`, `#suppliers`, `#customers`, `#exhibitions`,
`#stats`, `#bill-12`, `#website`, `#settings`), so a link opens the same thing on either.

Old `/stock` links still work: every `/stock/…` address forwards (308, which
keeps a phone's waiting sales intact) to `/team/…`, or to `/master/…` for the
dashboard, unlock and report files. A phone that had the old app installed
drops its old offline copy by itself; add `/team` or `/master` to its home
screen again.

| View | Who | What it does |
|---|---|---|
| **Purchase** (mehendi green) | Workers | 1. Photo of a supplier bill → Gemini reads the items. 2. Check each item: the tag name, cost, price and sizes. **MU 50%**, **MU 100%** and **MU 200%** set the selling price to the cost plus that markup, rounded up to ₹100. Every piece needs a size (Free size if it has none), because the size prints on the tag. Pick the supplier from the shop's list (the name read from the bill is picked already, and "Someone else" adds a new one). Purchase doesn't ask where the pieces go: they start on the shop's first rack, and Master's Inventory moves them. 3. Print the tags (40 × 30 mm, or 50 × 25 mm) on a Bluetooth label printer. Each piece gets a code like `D-1020-3`. Website photos are also here. **Return**, next to Purchase: goods going back to a supplier. Scan or type the pieces; each shows its supplier and cost. Only pieces still in stock can go (not sold, not gone back already), and only one supplier's pieces in one return. The supplier comes from each piece's bill; for a piece with no bill, pick the supplier from the list. Add a note if you like, check the total cost and confirm. The return gets a number (`RT/26-27/0001`), its pieces leave the stock list, their rack or exhibition, and the website. A return made by mistake can be undone the same day from the list below. A return needs the internet |
| **Sale** (kumkum red) | Workers | Pick where the sale happens: **Home**, or an exhibition that is on now (a new show is added in Master). Scan tags (Bluetooth scanner, camera or typing), change a price, take the customer's name, phone number and payment (name and number are optional), complete the sale. The number starts at +91; NRI customers' numbers take their country code (+1, +44, +971, +65, +61). After the sale, two buttons send the bill: **on WhatsApp** or **as a text message**. The message is the bill itself: a greeting by name, the bill number and date, each piece with its size and price, the total and how it was paid, then links to the website (`https://www.rangoli-boutique.com/?ref=bill`, so Master's Website can count who came from a bill) and the shop's Instagram. There is no GST anywhere in the app. **Exchange**, next to Sale: scan a piece the customer brought back and its bill opens (or type the bill number, their number or name), tick what came back, scan what they take instead. The exchange gets its own bill number; the customer pays the difference by card, Google Pay or cash, or gets it back in cash or Google Pay, or it is an even exchange. No time limit. Pieces that come back go back into stock where the exchange happened |
| **Master** (neel blue), at `/master` | Owner only | Today's sales, stock at cost and margin, then seven tiles, two to a row (Settings alone on the last): **Inventory** (search by code, name, size or supplier, filter by status and place; tap a piece to change it: name, size, price, cost, supplier, the day it came in, where it is, in stock or missing; ask for a new tag, remove one added by mistake, put its design on the website or take it off, with its photo), **Suppliers** (what each one sold, their margin; tap one for their pieces), **Customers** (spend, bills and pieces; **Their bills** and **WhatsApp**), **Exhibitions** (stall fee, pieces out and back, what is left after the fee; closing a show marks unreturned pieces missing), **Business stats** (the month's figures, below) with the **Bills** (find, fix or cancel one), **Website** (who came to www.rangoli-boutique.com in the last 7, 30 or 90 days, below), and **Settings** (what the customer's bill says). There is no stock count any more; the server still accepts counts already waiting on a phone |

**Suppliers.** The 14 suppliers on the shop's FY 2026-27 purchase sheet
(Apr–Oct 2026) are loaded by migration `e5f6a7b8c9d0`, with their GSTINs and
last bill dates. The Purchase picker lists the six with the latest bill, counting
both bills saved in the app and the sheet's dates. A bill read from a photo, or
saved, lands on the shop's supplier when the name matches, else when the GSTIN
matches, else when the name matches once "M/S", anything in brackets and
"Pvt. Ltd." are set aside. So "K.C. DESIGNER SUITS (A Unit of Abhilasha
Creation Pvt. Ltd.)" is K.C. Designer Suits, not a new supplier. The shop's
own GSTIN is never taken as a supplier's.

The look is plain and quiet: white screens with thin grey lines, and colour
only on the view's tab and its main button (green for Purchase, red for Sale
and Exchange, blue for Master), so anyone can tell from across the counter which
view a phone is in. Phones set to dark mode get a dark version. The type is
Anek Latin; piece codes are set narrow and totals wide.

Master asks for the **owner password** and locks again after 10 minutes
without use, or with its **Lock** button. Rangoli Team neither unlocks nor
locks it, so the owner can keep Master open in one tab and Purchase in another. Workers never
get margins or stall fees on their phone; the server leaves them out. Costs
show only in Purchase and its Return tab.
Counts and moves queued while Master was unlocked still save later (for example
at a venue with no signal), for up to 7 days.

**Face ID.** With Master open, **Settings → Face ID** sets it up on the owner's
own phone (on a Mac it is Touch ID): it asks for the owner password once more,
so a Master left open on the shop laptop is not enough, then a tap turns Face ID
on. The lock screen then offers **Unlock with
Face ID** above the password box: as the main button on a phone or laptop that
has it, as a plain one elsewhere. The password always works too. Face ID only
opens Master, its failed checks count as wrong tries like a wrong password, and
changing `STOCK_OWNER_PASSWORD` turns off every Face ID set up before. It needs
`APP_URL` set to `https://www.rangoli-boutique.com`: it then works on www and
the bare domain. Anywhere else (the Railway address) it says so instead of
starting. Set it up only on the owner's own
devices: anyone who can unlock that phone or laptop could open Master.

Wrong tries (the shop password, the owner password and Face ID) are counted in
the database, so both server processes count the same ones: 5 from one address,
or 30 from anyone, shut that sign-in for 15 minutes.

The website follows the pieces: a design shows **Sold** when its last piece is
sold, and its sizes are the sizes still in stock.

## Turning it on (Railway)

Set these on the service that serves www.rangoli-boutique.com (named `worker`
in this project):

| Variable | Value |
|---|---|
| `STOCK_PASSWORD` | The shop password for the phone and the laptop. Changing it signs every device out. |
| `STOCK_OWNER_PASSWORD` | The owner's second password for Master and the dashboard. It must differ from `STOCK_PASSWORD`. Until it is set, Master stays shut; Purchase and Sale still work. |
| `GEMINI_API_KEY` | Already used for AI photos; also reads supplier bills. Without it, bills are typed in. |
| `GEMINI_BILL_MODEL` | Optional. Defaults to `gemini-4-hydrogen` (Gemini 4 Hydrogen). If Google refuses that model, bills are read with `gemini-2.5-flash` instead. |

Deploying runs `flask db upgrade`, which adds the stock tables
(migration `d4e5f6a7b8c9`). Nothing changes for existing products.

## On the phone

1. Open `www.rangoli-boutique.com/team` and sign in with the shop password. The
   owner also opens `www.rangoli-boutique.com/master`.
2. Add each to the home screen (Share → Add to Home Screen on iPhone; ⋮ → Add to
   Home screen on Android). They show up as Rangoli Team and Rangoli Master.
3. Pair the Bluetooth barcode scanner in keyboard (HID) mode. Scans work on
   every screen without tapping a box first.
4. Without a scanner, tap the camera button beside the scan box and hold the
   tag's barcode inside the white frame, a hand's length from the phone. Chrome
   on Android reads it with the phone's own barcode reader; iPhones use the
   app's (`scan.js`), which also works with no signal.
5. Shop settings (in Master): fill in the address so it appears on bills.

## Printing tags from the phone (Bluetooth or cable)

Purchase's last step prints straight to a label printer, by Bluetooth Low
Energy or by a USB cable plugged into the phone: the shop's **Phomemo M110**
(it shows up as `M110-…`), or any label printer that understands TSPL (most
cheap 2-inch thermal label printers do).

- **Printer settings** on the tags screen: **Label size** is 40 × 30 mm (the
  shop's rolls) or 50 × 25 mm. **Printer make** is worked out from the
  printer's name: Phomemo printers (M110, M220…) get Phomemo's own commands,
  everything else gets TSPL. The 40 × 30 mm tag has RANGOLI, the shop's
  phone (75691 78501) and Instagram (rangoli.poonam) on top, then the
  barcode, the name on one line, and the price and size
  in a black band. A piece saved before sizes were required gets an empty
  box there to write the size in.
- A Phomemo printer talks to one device at a time. Close the Phomemo app on
  any phone before connecting from Rangoli Team.
- If a Phomemo printer ever stops printing and its light says it is waiting
  for data, switch it off and on: it is holding half a tag.
- **Android:** use Chrome. Tap **Bluetooth** on the tags screen and pick the
  printer; the phone remembers it.
- **Cable (Android or a laptop, Chrome):** plug the printer into the phone
  (a USB-C cable, or an OTG adapter), tap **Cable** and pick it. The phone
  remembers it and connects again when the cable goes back in. Not tried yet
  on the shop's M110 over a cable.
- **Mac or PC:** Chrome works too; no pairing in the computer's Bluetooth
  settings is needed.
- **iPhone:** Safari and Chrome on iPhone have no Web Bluetooth. Open the app
  in the free **Bluefy** browser instead. No iPhone browser can use a printer
  on a cable (iOS has no WebUSB or Web Serial): use Bluetooth.
- Use **Print a test tag** first. If the tag comes out black, tick **Flip the
  colours**; if it prints upside down, tick **Turn tags around**; if it is faint,
  raise **Darkness**. A 300 dpi printer needs **Printer resolution** changed.
- After printing, the phone asks whether every tag came out right. Only a
  **Yes** marks the tags printed, which is what puts a design on the website
  (once it also has a photo).

## Master on the laptop

`www.rangoli-boutique.com/master` on a laptop opens `/master/dashboard`: after
the shop password it asks for the owner password, and it locks again after 10
minutes without use or with the **Lock** button. Its tabs are the phone's seven
tiles, in the same order.

| Tab | What it shows |
|---|---|
| Inventory | Every piece, searchable by code, name, supplier or size, filtered by status and place. Click a piece to change anything about it: the name (for every piece of the design), size, selling price, cost, supplier (for every piece on that supplier bill), the day it came in, where it is, In stock or Missing. Ask for a new tag (it shows under Print tags on the phone), see every change made, put the design on the website or take it off, add or change its photo and the words on the website. A piece added by mistake can be removed if it was never on a bill, or only on bills that were cancelled; otherwise the editor says which bill stops it. The supplier bill always stays, with its photo, even after its last piece is removed |
| Suppliers | Per supplier: bills, pieces bought and sold, what was paid, what was sent back (pieces and their cost) and the margin on what sold. Click a supplier for their pieces in Inventory |
| Customers | Customers by phone number (with the country code for numbers from abroad): the name given at their latest sale, bills, pieces, spend, first and last bill. Click the number of bills to see them |
| Exhibitions | Per show: pieces taken, sold, still out or missing, sales, stall fee and what is left after the fee. A show's name opens it (to pack pieces, scan them back or close it); **Start an exhibition** adds one |
| Business stats | For the chosen month: profit, sales (with how many were exchanges), stock at cost at the start and end of the month, pieces unsold for 90+ days, how the profit adds up (sales − cost of what sold − stall fees − other costs), the oldest unsold pieces, suppliers and where the sales came from. Below that, **Bills**: every bill, newest first, searchable by bill number, tag code, name or phone. Open one to change the customer's name and number, how they paid, where it was sold or a piece's price, take a piece off (it goes back into stock where it was) or add one. **Cancel this bill** keeps its number, marks it cancelled, puts its pieces back into stock and takes it out of every figure. An exchange bill only lets the name and number change; a bill with a piece exchanged later can't be cancelled. After a change, send the corrected bill on WhatsApp or as a text message |
| Website | Who came to www.rangoli-boutique.com in the last 7, 30 or 90 days (India days): visitors (a person counts once a day), WhatsApp taps, visitors from the bill message (the bill's website link ends in `?ref=bill`), designs looked at and pages opened, the first three against the same number of days before. Visitors each day as bars, with a mark under each day with WhatsApp taps and the numbers day by day. Where people came from, phone or laptop, what shoppers picked on the phone site's first screen, and the 10 most looked-at designs (click a code for its pieces in Inventory). Counted without cookies; shop phones signed in to Team aren't counted |
| Settings | What the customer's bill says (shop name, address, phone) and signing out |

- Staff and rent are not in the app, so each month's **Staff and tailoring**
  and **Rent, electricity, other** are typed in on Business stats. Until both
  are added, the profit says "so far".
- A show's stall fee counts in the month it starts.
- **Sales for the accountant (CSV)** lists each piece sold that month with its
  bill number, price, cost and profit; a cancelled bill is one line saying
  Cancelled, so the numbers have no gaps. **Purchase bills (CSV)** lists that
  month's supplier bills with their value, then that month's returns to
  suppliers as minus lines (an undone return is a line of zeros saying undone).
  Neither has GST.
- Business stats shows what went back to suppliers that month (pieces and
  cost) under Stock. A returned piece leaves the stock on the day it went back.
- Stock on a past day is worked out from when each piece was received, sold,
  brought back, marked missing or sent back to the supplier.
- An exchange is not counted as a new bill: a piece brought back takes one off
  the pieces sold and its price off the sales.
- A bill added long after its stock arrived can carry the day it arrived
  (`received_on` on `POST /team/api/bills`, between the bill date and today).
  The pieces then count as stock from that day, and the month list goes back
  to the earliest supplier bill.

## How the pieces fit

- `stock_pieces`: one row per physical piece, with its code, size, cost
  (as typed in Purchase), selling price, status (`IN_STOCK`, `SOLD`, `MISSING`,
  `RETURNED`) and place. `RETURNED` means sent back to the supplier.
- `stock_sales` and `stock_sale_items`: each sale with the customer's name and
  phone number (both may be empty) and its bill number (`RB/26-27/0001`,
  numbered per financial year). The server still stores a GST split for each
  line in case it is ever needed, but nothing shows it.
- Laptop changes (migration `b8c9d0e1f2a3`): `stock_sales.cancelled_at` marks a
  cancelled bill, which every report, the home figures, exhibitions, customers
  and the Exchange search leave out. `stock_edits` records every change made on
  the laptop in plain words (kinds `PIECE`, `DESIGN`, `SALE`, `SALE_CANCELLED`,
  `PIECE_REMOVED`). A piece taken off a bill, or on a cancelled bill, goes back
  to the rack it was sold from and its `SOLD` move is deleted, as if it was
  never sold (the shop's first rack when that exhibition has closed). A removed
  piece is deleted with its moves; the phones drop it on their next sync from
  the `removed` list in `/team/api/sync`.
- Removing a piece from a cancelled bill (migration `c9d0e1f2a3b4`):
  `stock_sale_items.piece_id` may be empty. When a piece whose only bills were
  cancelled is removed, those lines keep their code, name, size and price and
  lose the link to the piece, so the cancelled bill still reads the same.
- The website: a design shows on rangoli-boutique.com when its status is
  `PUBLISHED` (or `SOLD_OUT`, shown as sold out). It goes on by itself once it
  has a photo and a printed tag, or by hand from the inventory on the phone or
  the laptop (`POST /team/api/products/<dress_id>/website`, needs a photo).
  Taken off by hand it stays off. Its price on the website is the lowest
  price of its pieces in stock.
- Exchanges (migration `a7b8c9d0e1f2`): an exchange is a new sale with
  `exchange_of_id` pointing at the earlier bill. Each piece brought back is a
  line with a negative amount and `returned_item_id` pointing at the line it
  undoes (unique, so a piece is exchanged once per sale). The payment is
  `EVEN` when nothing changes hands. `GET /team/api/sales/find?q=` finds a bill
  by a piece code, bill number, phone number or name, without costs.
- Phone numbers are stored with their country code, digits only
  (`919876543210`, `14155550123`). Ten digits on their own are Indian.
- `stock_moves`: every change of place or status (`RETURNED` for a piece
  brought back in an exchange, `TO_SUPPLIER` for a piece sent back to its
  supplier).
- Returns to suppliers (migration `e1f2a3b4c5d6`): `supplier_returns` is one
  return (number `RT/26-27/0001`, numbered per financial year with its own
  Postgres lock, the supplier, the day, a note, the total cost and
  `cancelled_at` when undone); `supplier_return_items` lists its pieces with
  their code, name, size and cost, so the return still reads the same if a
  piece is later removed. Sending pieces back sets them `RETURNED`, takes them
  off their rack or exhibition (a `TO_SUPPLIER` move) and updates the website.
  A returned piece can't be sold, exchanged, moved, counted, edited to another
  place or status, or removed. Undoing a return (the same India day only)
  deletes those moves and puts each piece back where it was (the shop's first
  rack when that exhibition has closed). The API, all for signed-in phones:
  `GET /team/api/returns/piece/<code>` (a piece's supplier and cost, or why it
  can't go back), `POST /team/api/returns` (`{ref, codes, supplier, note}`; a
  resend with the same `ref` returns the first result), `GET /team/api/returns`
  (the latest 20) and `POST /team/api/returns/<id>/undo`. A returned piece
  reaches the phones on their next sync with its new status and drops off
  their lists.
- `stock_ops`: each change from the phone, applied once. A resend after a lost
  reply returns the first result instead of making a second sale. Saving a
  supplier bill works the same way, so a second tap or a retry never makes the
  pieces twice.
- Bill numbers are taken one sale at a time (a Postgres advisory lock), so two
  phones selling in the same second get consecutive numbers.
- The API is under `/team/api/` and needs the signed-in shop session plus an
  `X-Stock-App: 1` header on writes. Master's routes (`/team/api/master`,
  exhibitions, locations, shop settings, reports) also need the owner unlock
  and answer `403 owner_locked` without it. The bill page `/bill/<token>` is
  public with an unguessable token.
- `app/static/stock/bt-print.js` draws each tag on a canvas and sends it to
  the printer over Web Bluetooth or WebUSB (Phomemo's commands or a TSPL
  bitmap). On a cable it uses the printer interface (class 7) if there is
  one, else a vendor or serial (CDC data) one.
- `app/static/stock/scan.js` reads tag barcodes (Code 128) from the camera on
  phones whose browser has no `BarcodeDetector`, which is every iPhone. It
  checks lines across the middle of the picture at a few angles, needs the
  check digit and the clear space on both sides, and the app waits for two
  lines (or two pictures in a row) to agree before it takes a code.

Tests: `.venv/bin/python -m pytest tests/ -k stock`.
