# n8n Workflow Design — Business → Contacts → Menu → Prices

Pipeline overview (linear with branches):

```
Trigger → Split In Batches → [Phase 1: Discover & Contacts]
                          → [Phase 2: Menu Locator]
                          → [Phase 3: Menu Extract (HTML | OCR)]
                          → [Phase 4: Item/Price Parser]
                          → Merge → Set (final JSON) → Output
```

The workflow is built entirely from n8n core nodes (HTTP Request, HTML Extract,
Code, IF, Switch, Split In Batches, Set, Merge). No paid APIs.

---

## 0. Inputs

**Manual Trigger** (or Webhook) feeds an array:

```json
{ "businesses": ["Joe's Pizza NYC", "Lucia Trattoria Boston"] }
```

**Split In Batches** node — batch size `1`, so each business runs through the
pipeline independently and failures are isolated.

A **Set** node at the top of the loop captures the canonical run timestamp
once per item:

- Field `scraped_at` = `={{ $now.toUTC().toFormat("yyyy-MM-dd HH:mm:ss") }} UTC`
- Field `business_name` = `={{ $json.business }}`

This `scraped_at` is propagated through every downstream node and stamped
onto every menu item row at the end.

---

## Phase 1 — Discover & Extract Contacts

### 1.1 HTTP Request — DuckDuckGo HTML search
Free, no key required.

- Method: `GET`
- URL: `https://html.duckduckgo.com/html/?q={{ encodeURIComponent($json.business_name + " official website menu contact") }}`
- Response Format: `String`
- Headers: `User-Agent: Mozilla/5.0 (compatible; n8n-bot)`
- Continue On Fail: `true`

### 1.2 HTML Extract — pull result links
- Source Property: `data`
- Extraction Values:
  - `results` → CSS `a.result__a` → Attribute `href` → Return Array

### 1.3 Code node — pick canonical website
Filter out social/aggregator domains so we get the actual business site:

```js
const socials = ['facebook.com','instagram.com','twitter.com','x.com','tiktok.com','yelp.com','tripadvisor.com','doordash.com','ubereats.com','grubhub.com'];
const links = ($json.results || []).map(u => {
  try { return new URL(u.startsWith('//duckduckgo') ? 'https:' + u : u).toString(); } catch { return null; }
}).filter(Boolean);
const website = links.find(u => !socials.some(s => u.includes(s))) || null;
const social_media = [...new Set(links.filter(u => socials.some(s => u.includes(s))))];
return [{ json: { ...$json, website, social_media } }];
```

### 1.4 HTTP Request — fetch homepage
- URL: `={{ $json.website }}`
- Response Format: `String`
- Continue On Fail: `true`
- Timeout: `15000`

### 1.5 Code node — regex contacts + crawl candidates
Parses email, phone, social URLs from the homepage HTML and surfaces likely
menu links (`/menu`, `/food`, anchor text containing "menu") for Phase 2.

```js
const html = $json.data || '';
const email = (html.match(/[\w.+-]+@[\w-]+\.[\w.-]+/) || [null])[0];
const phone = (html.match(/(\+?\d{1,2}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}/) || [null])[0];

const socialsRe = /https?:\/\/(www\.)?(facebook|instagram|twitter|x|tiktok)\.com\/[^"'\s<>]+/gi;
const social_media = [...new Set([...(html.match(socialsRe) || []), ...($json.social_media || [])])];

const base = new URL($json.website);
const menuLinks = [...html.matchAll(/<a[^>]+href="([^"]+)"[^>]*>([^<]*)<\/a>/gi)]
  .filter(m => /menu|food|drinks|carte/i.test(m[1] + ' ' + m[2]))
  .map(m => new URL(m[1], base).toString());

return [{ json: { ...$json, email, phone, social_media, menu_candidates: [...new Set(menuLinks)] } }];
```

---

## Phase 2 — Menu Locator

### 2.1 IF node — do we have menu candidates?
Condition: `{{ $json.menu_candidates.length }}` > 0
- **True** → 2.2
- **False** → 2.4 (social fallback)

### 2.2 HTTP Request — fetch first menu candidate
- URL: `={{ $json.menu_candidates[0] }}`
- Response Format: `String` (n8n auto-detects binary for PDFs/images when
  Response Format is set to `File`; we use a Switch right after)
- Continue On Fail: `true`

### 2.3 Switch node — content-type routing
Read `$response.headers["content-type"]`:
- `text/html*` → 3.1 (HTML parser)
- `application/pdf` → 3.2 (OCR PDF)
- `image/*` → 3.2 (OCR image)
- default → 2.4 (social fallback)

### 2.4 HTTP Request — Instagram/Facebook fallback
Fetch first social URL, then re-run the regex/menu-link scan from 1.5 against
its HTML. If still nothing, the final Set node emits `menu_items: null`.

---

## Phase 3 — Menu Extraction

### 3.1 HTML Extract — menu items from page
Most restaurant CMSes (Squarespace, Wix, WP food plugins) expose menu items
with one of a small set of class patterns. Extract permissively, then dedupe:

- Extraction Values (Return Array, Trim):
  - `names` → CSS `.menu-item-title, .menu-item__name, .menu_item_name, h3.menu-item, .dish-name`
  - `prices` → CSS `.menu-item-price, .menu-item__price, .price, .dish-price`
- If both arrays are non-empty and equal length, zip them in 4.1.
- If empty, fall through to a Code node that runs a generic regex on the HTML:
  ```js
  const html = $json.data;
  const rows = [...html.matchAll(/>([A-Z][A-Za-z0-9 '&-]{2,60})<[^]{0,300}?(\$\d{1,3}(?:\.\d{2})?)/g)]
    .map(m => ({ item: m[1].trim(), price: m[2] }));
  return [{ json: { ...$json, pairs: rows } }];
  ```

### 3.2 OCR branch (PDF / image menus)

**3.2a HTTP Request — re-download as binary**
- Same URL, Response Format: `File`, Property: `data`.

**3.2b HTTP Request — OCR.Space free endpoint**
- URL: `https://api.ocr.space/parse/image`
- Method: `POST`
- Body Type: `Multipart-Form-Data`
  - `file` → Binary, property `data`
  - `apikey` → `helloworld` (the documented public/free key) or your own free key
  - `isTable` → `true`
  - `scale` → `true`
  - `OCREngine` → `2`
- Response Format: `JSON`
- The free tier handles PDFs up to ~5MB; for larger files, the alternative is a
  self-hosted Tesseract container (`hertzg/tesseract-server`) reachable via
  HTTP Request to `http://tesseract:8884/tesseract` with the same multipart
  body — drop-in replacement, no other changes.

**3.2c Set/Code — flatten OCR text**
```js
const parsed = $json.ParsedResults || [];
const text = parsed.map(p => p.ParsedText).join('\n');
return [{ json: { ...$json, ocr_text: text } }];
```

---

## Phase 4 — Item & Price Parser

### 4.1 Code node — normalize to `{item, price}` rows
Single parser handling both HTML-zipped pairs and OCR text. Currency-agnostic
(matches `$`, `€`, `£`, bare decimals) and strips descriptions/modifiers:

```js
const out = [];
const push = (item, price) => {
  const name = (item || '').replace(/\s{2,}/g,' ').replace(/[\.\-–—:]+$/,'').trim();
  const p = (price || '').trim();
  if (name && p && name.length <= 80) out.push({ item: name, price: p });
};

if (Array.isArray($json.pairs) && $json.pairs.length) {
  for (const r of $json.pairs) push(r.item, r.price);
} else if (Array.isArray($json.names) && Array.isArray($json.prices) && $json.names.length === $json.prices.length) {
  $json.names.forEach((n,i) => push(n, $json.prices[i]));
} else if ($json.ocr_text) {
  const priceRe = /([£€$]\s?\d{1,3}(?:[.,]\d{2})?|\d{1,3}[.,]\d{2})/;
  for (const line of $json.ocr_text.split(/\r?\n/)) {
    const m = line.match(priceRe);
    if (!m) continue;
    const price = m[0];
    const item = line.slice(0, m.index).replace(/[.\-–—…]+$/,'').trim();
    push(item, price);
  }
}

// Dedupe by item name, keep first (most recent / top-of-page) price.
const seen = new Set();
const menu_items = out.filter(r => {
  const k = r.item.toLowerCase();
  if (seen.has(k)) return false;
  seen.add(k); return true;
});

return [{ json: { ...$json, menu_items: menu_items.length ? menu_items : null } }];
```

The "most recent price" requirement is satisfied because we always start from
the live-fetched page or PDF at request time, and the dedupe keeps the
first-seen occurrence (menus list current prices once; specials/strikethroughs
sit later in the DOM/page).

---

## Phase 5 — Final shape

### 5.1 Set node — build the contract
Keep Only Set: `true`. Fields:

- `business_name` ← `={{ $json.business_name }}`
- `scraped_at`    ← `={{ $json.scraped_at }}`
- `contact.email`        ← `={{ $json.email || null }}`
- `contact.phone`        ← `={{ $json.phone || null }}`
- `contact.website`      ← `={{ $json.website || null }}`
- `contact.social_media` ← `={{ $json.social_media || [] }}`
- `menu_items`           ← `={{ $json.menu_items }}`  *(null when nothing found)*

### 5.2 Code node — stamp `scraped_at` onto each row
Required by the spec ("append the exact date and time … to every extracted
item row"):

```js
const ts = $json.scraped_at;
const rows = ($json.menu_items || []).map(r => ({ ...r, scraped_at: ts }));
return [{ json: { ...$json, menu_items: rows.length ? rows : null } }];
```

Final per-business JSON matches the spec:

```json
{
  "business_name": "Joe's Pizza NYC",
  "scraped_at": "2026-05-12 14:37:02 UTC",
  "contact": {
    "email": "info@joespizzanyc.com",
    "phone": "(212) 366-1182",
    "website": "https://www.joespizzanyc.com",
    "social_media": ["https://instagram.com/joespizzanyc"]
  },
  "menu_items": [
    { "item": "Cheese Slice", "price": "$3.50", "scraped_at": "2026-05-12 14:37:02 UTC" }
  ]
}
```

---

## Failure handling — at a glance

| Failure                              | Behavior                                                  |
|--------------------------------------|-----------------------------------------------------------|
| Search returns no canonical site     | `website: null`, fall through to social fallback (2.4)    |
| Homepage blocks (403/timeout)        | `Continue On Fail` → social fallback                      |
| No menu link found                   | Social fallback → if still nothing, `menu_items: null`    |
| Menu is PDF/image                    | OCR branch (3.2)                                          |
| OCR returns empty / errored          | Parser yields `[]` → final Set writes `menu_items: null`  |
| Any phase throws                     | Item is isolated by Split In Batches; loop continues      |

## Node inventory (count: 14)

1. Manual Trigger
2. Split In Batches
3. Set (run timestamp + business name)
4. HTTP Request (DDG search)
5. HTML Extract (search results)
6. Code (pick website + socials)
7. HTTP Request (fetch homepage)
8. Code (regex contacts + menu candidates)
9. IF (has menu candidates?)
10. HTTP Request (fetch menu page) + Switch (content-type)
11. HTML Extract / Code (HTML menu parse) **or** HTTP Request → HTTP Request (OCR) → Code (flatten)
12. Code (unified item/price parser)
13. Set (final JSON contract)
14. Code (stamp scraped_at on each row)

The OCR sub-branch shares the final parser/Set nodes via a Merge (mode:
`Append`) — that keeps the post-OCR path from duplicating downstream nodes.
