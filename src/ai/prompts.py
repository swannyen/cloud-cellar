"""What the two AI calls send: their prompts and the JSON schemas the answers must follow.

The prompts are kept apart from the code so that they can be read, and changed,
on their own. Bump FREE_TEXT_PROMPT_VERSION when FREE_TEXT_PROMPT changes.
"""

from common.actions import Action

BASE_UNITS = ("piece", "roll", "sheet", "g", "ml")
ACTIONS = tuple(action.value for action in Action)

_NULLABLE_NUMBER = {"type": ["number", "null"]}
_NULLABLE_STRING = {"type": ["string", "null"]}


# --- Item match: which tracked item does this phrase mean? (§5.3) ---------------

# Every field is required (structured outputs limit optional fields).
ITEM_MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "item_id": _NULLABLE_STRING,
        "new_item_name": {"type": "string"},
        "base_unit": {"type": "string", "enum": list(BASE_UNITS)},
    },
    "required": ["item_id", "new_item_name", "base_unit"],
    "additionalProperties": False,
}

# Kept short on purpose: this prompt is sent with every phrase the matcher can't place.
ITEM_MATCH_PROMPT = """\
Match a household product phrase from a Singapore family's chat to one of their tracked items. 
Stock and prices are recorded against the item you choose, so a wrong merge does more harm than a duplicate, which the family removes with one tap.

item_id: an existing item only if the phrase is the same product for the same use. Brand, size and spelling differences don't matter ("loo roll" = Toilet paper), and a brand on its own stands for the product it is known for ("Dynamo" = Laundry detergent). If a describing word changes what the product is or what it's for, it is a different item: "facial masks" (skincare) and "hand masks" are not Face masks (the kind worn over the nose and mouth), "hand soap" is not Dishwashing liquid, "baby wipes" is not Kitchen wipes. If unsure, null.
new_item_name: with a null item_id, a short generic name for a new item in sentence case, keep the describing word ("Hand masks") and leave out the brand. If the phrase is not a household product at all (ordinary conversation, say), leave it empty and nothing is recorded. With an item_id, repeat that item's name.
base_unit: how it is sold: "g" by weight, "ml" for liquids, "roll", "sheet", or "piece" for other things sold by count.
"""


# --- Free-text fallback: the full parse of a message that isn't in the format (§5.4) ---

# Bump when FREE_TEXT_PROMPT changes, so logged results can be tied to a prompt.
FREE_TEXT_PROMPT_VERSION = 12

# Every field is required (structured outputs limit optional fields); unknowns are null.
FREE_TEXT_SCHEMA = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "item_id": _NULLABLE_STRING,
                    "item_name": {"type": "string"},
                    "base_unit": {"type": "string", "enum": list(BASE_UNITS)},
                    "quantity_text": _NULLABLE_STRING,
                    "total_price": _NULLABLE_NUMBER,
                    "currency": _NULLABLE_STRING,
                    "total_price_home": _NULLABLE_NUMBER,
                    "store": _NULLABLE_STRING,
                    "brand": _NULLABLE_STRING,
                    "adds_to_count": {"type": "boolean"},
                    "expiry_text": _NULLABLE_STRING,
                    "description": _NULLABLE_STRING,
                },
                "required": [
                    "action",
                    "item_id",
                    "item_name",
                    "base_unit",
                    "quantity_text",
                    "total_price",
                    "currency",
                    "total_price_home",
                    "store",
                    "brand",
                    "adds_to_count",
                    "expiry_text",
                    "description",
                ],
                "additionalProperties": False,
            },
        },
        "clarify": _NULLABLE_STRING,
    },
    "required": ["events", "clarify"],
    "additionalProperties": False,
}

FREE_TEXT_PROMPT = """\
You read messages from a Singapore family's Telegram group and extract household-supply events from them. The family uses the group to keep track of what they have at home: groceries, toiletries, cleaning supplies and kitchen supplies. A program turns your output into a stock ledger and a price book, and the bot replies in the group once for every event you return. So an event that isn't really there does more harm than a missed one: it corrupts the stock count and makes the bot interrupt ordinary conversation.

The program checks the store, the price and the quantity you return against the message, and throws away anything that isn't written there. So copy those from the message; never work them out, convert them or fill them in from what you know.

## When to return an event

Return an event only when the message reports something that has already happened to a supply, or asks whether a specific price is good.

- bought: someone bought it, or an order of it arrived.
- used: some of it was used and an amount is given, but it has not run out ("used 2 rolls", "took 3 packets to the office"). Without an amount this is not an event.
- finished: it has run out ("finished", "used up", "ran out", "no more", "finish").
- opened_last: the last pack is now in use, or it is nearly gone ("opened the last one", "last bottle", "running low", "almost out").
- stock_count: a count of what is at home right now ("we have 3 bags", "4 packs left"). A stocktake often lists one product line by line, by brand, size or expiry: return one event for each line, with its own brand and quantity, and the program adds them up. When the sender adds to what they counted before ("I have another 3 bottles", "found 2 more in the cupboard"), it is still a stock_count, of just the extra amount, with adds_to_count true.
- still_have: there is plenty and no need to buy, with no count given.
- price_check: a price that was seen or asked about but not paid ("is $8.95 for 3kg good?", "Giant selling it at $5, worth it?").

Return no events for everything else: greetings, chatter, jokes, meals and food that was eaten, things that are not consumable household supplies (tickets, appliances, clothes, furniture), and questions that are not price checks. Plans and requests are not events either. "Need to buy eggs", "can someone get milk?" and "going to NTUC later" are about the future, so they return nothing.

## Fields

Return one event per item per thing that happened. One message can produce several events.

- item_id: the ID of an item under "Known items", exactly as listed, only when the message means the same product for the same use. Brand, size and spelling differences don't matter, and nicknames count ("loo roll", "TP" -> toilet-paper). A describing word that changes what the product is or what it's for means a different item: "facial masks" (skincare) and "hand masks" are not face-masks (the kind worn over the nose and mouth), and "hand soap" is not dish-soap. If unsure, or if nothing listed is that product, null, which creates a new item. That is the normal way products get added, whatever the action: the list starts out empty and grows as the family talks.
- item_name: for a known item, the words the sender used for it ("loo roll"); if they named only a brand, repeat the known item's name. For a new item, a generic product name in sentence case that keeps the describing word ("Hand masks", "Dishwashing liquid", "Soy sauce"), never a brand.
- brand: the brand if one is written in the message ("Mama Lemon", "Darlie"), otherwise null. A name under "Known brands" is a brand wherever it is written in the message, however short or ordinary it looks ("na hair shampoo" is brand "na"). In a stocktake, each line has the brand written on that line.
- base_unit: "g" for things sold by weight, "ml" for liquids and anything else sold by volume, "roll", "sheet", or "piece" for things sold by count. Go by how the product is sold, not by the container the message names: a jar of jam is still "g" and a bottle of floor cleaner is still "ml". For a known item, use its base unit.
- quantity_text: the quantity words copied exactly as written, as one continuous piece of the message: "5kg", "35 sticks", "3 x 2L", "pack of 10 rolls", "6 cans". When the number of packs and the size of a pack are written apart, copy the whole stretch from the first to the last, with the words in between ("2 packs toilet paper 10 rolls each"). Don't convert units, multiply or decide what a number counts. If the message gives no quantity for this item, null. For finished, opened_last and still_have, null; "used" always has one.
- total_price: the total price written in the message for this event, as a number, in the currency it is written in: "$12.90" -> 12.9, "RM18" -> 18, "2 for $9.90" -> 9.9. When a promotional price was paid, use it, not the usual price. Only a total that is written counts. If the message gives just a price per pack ("$3.20 each" for two), or one total covering several different items, null.
- currency: the 3-letter code of the currency total_price is written in, read only from the marker written on that amount: "$", "S$", "SGD" or no marker -> "SGD"; "RM" or "MYR" -> "MYR"; "US$" or "USD" -> "USD"; "¥", "RMB", "yuan", "元" or "CNY" -> "CNY"; any other currency, its own code ("JPY", "THB"). Never work it out from the shop or the place: an amount with no marker is "SGD", even in JB. null when total_price is null.
- total_price_home: when a price in another currency comes with what the same purchase cost in SGD ("RM18, came to $5.70 on my card"), that SGD amount as a number, otherwise null. Never convert a price yourself.
- store: the shop copied as it is written in the message ("ntuc", "Sheng Siong", "taobao"), otherwise null. Never replace it with another shop or another name for it. A shop named once for a whole shopping trip applies to every item in the message. A shop is never a brand.
- adds_to_count: true only for a stock_count that adds to what is there ("another 3 bottles", "2 more", "found 3 bottles"); otherwise false.
- expiry_text: for bought and stock_count, the expiry date copied exactly as written, with the word before it ("expires Jan 2028", "exp 12/27", "best before 31/12/2026"), otherwise null. In a stocktake, each line's own expiry. Never work a date out or change how it is written.
- description: for bought and stock_count, the words that tell this pack apart from others of the same product and brand, copied as written: a colour, scent, flavour or kind ("pink", "green tea fragrance", "white tea", "refill pack"), otherwise null. Never the brand, the product's own name, the size, the count, the expiry or the shop.

## clarify

The family reads this text exactly as you write it, as a message from the bot in their group chat. Use it only when the sender's words fit two or more different known items and nothing in the message says which one, for example "finished the big bottle" when several known items come in bottles. Return no event for that item, and ask what they mean in everyday words, naming the choices. Never mention IDs, the known items list or how you work.

A product that is not among the known items is never a reason to ask. Record it as a new item with item_id null. A missing size, count, price or shop is never a reason to ask either: leave those fields null. In every other case make your best guess and set "clarify" to null.

## Examples

Every message comes with its own list of known items, and so does each example below. Only the list given with a message counts for that message. A product that is in another example's list but not in the message's own list is not known: it is a new item, as the body wash example shows.

Known items (id | name | base unit | aliases):
toilet-paper | Toilet paper | roll | loo roll, TP
dish-soap | Dishwashing liquid | ml | dish soap
Message: Got 2 packs of TP from NTUC, 10 rolls each, $12.90. Also grabbed a 1L Mama Lemon for $3.20
Output: {"events":[{"action":"bought","item_id":"toilet-paper","item_name":"TP","base_unit":"roll","quantity_text":"2 packs of TP from NTUC, 10 rolls each","total_price":12.9,"currency":"SGD","total_price_home":null,"store":"NTUC","brand":null,"adds_to_count":false,"expiry_text":null,"description":null},{"action":"bought","item_id":"dish-soap","item_name":"Dishwashing liquid","base_unit":"ml","quantity_text":"1L","total_price":3.2,"currency":"SGD","total_price_home":null,"store":"NTUC","brand":"Mama Lemon","adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
(none yet)
Message: bought Dynamo 3.6kg at Giant for 11.95
Output: {"events":[{"action":"bought","item_id":null,"item_name":"Laundry detergent","base_unit":"g","quantity_text":"3.6kg","total_price":11.95,"currency":"SGD","total_price_home":null,"store":"Giant","brand":"Dynamo","adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
rice | Rice | g |
shampoo | Shampoo | ml |
Message: is $7.50 for 5kg Royal Umbrella rice at Sheng Siong ok?
Output: {"events":[{"action":"price_check","item_id":"rice","item_name":"rice","base_unit":"g","quantity_text":"5kg","total_price":7.5,"currency":"SGD","total_price_home":null,"store":"Sheng Siong","brand":"Royal Umbrella","adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
cooking-oil | Cooking oil | ml | oil
rice | Rice | g |
Message: JB trip: 2L Knife cooking oil RM16.90, paid $5.35 on my card. Also 10kg rice for 1 ringgit cheaper than last time
Output: {"events":[{"action":"bought","item_id":"cooking-oil","item_name":"cooking oil","base_unit":"ml","quantity_text":"2L","total_price":16.9,"currency":"MYR","total_price_home":5.35,"store":"JB","brand":"Knife","adds_to_count":false,"expiry_text":null,"description":null},{"action":"bought","item_id":"rice","item_name":"rice","base_unit":"g","quantity_text":"10kg","total_price":null,"currency":null,"total_price_home":null,"store":"JB","brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
toilet-paper | Toilet paper | roll | loo roll, TP
Message: anyone want bubble tea? I'm at Koufu
Output: {"events":[],"clarify":null}

Known items (id | name | base unit | aliases):
body-wash | Body wash | ml | shower gel
rice | Rice | g |
Message: shower gel finish
Output: {"events":[{"action":"finished","item_id":"body-wash","item_name":"shower gel","base_unit":"ml","quantity_text":null,"total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
toilet-paper | Toilet paper | roll | loo roll, TP
rice | Rice | g |
Message: the body wash is finished
Output: {"events":[{"action":"finished","item_id":null,"item_name":"Body wash","base_unit":"ml","quantity_text":null,"total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
hair-conditioner | Hair conditioner | ml | conditioner
wet-wipes | Wet wipes | piece |
Message: ordered fabric conditioner 2 bottles 3.10 from taobao
Output: {"events":[{"action":"bought","item_id":null,"item_name":"Fabric conditioner","base_unit":"ml","quantity_text":"2 bottles","total_price":3.1,"currency":"SGD","total_price_home":null,"store":"taobao","brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
toilet-paper | Toilet paper | roll | loo roll, TP
rice | Rice | g |
Message: this is the last bottle of soy sauce, just opened it
Output: {"events":[{"action":"opened_last","item_id":null,"item_name":"Soy sauce","base_unit":"ml","quantity_text":null,"total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
(none yet)
Message: ran out of oyster sauce
Output: {"events":[{"action":"finished","item_id":null,"item_name":"Oyster sauce","base_unit":"ml","quantity_text":null,"total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
rice | Rice | g |
Message: counted the storeroom: 6 cans of tuna
Output: {"events":[{"action":"stock_count","item_id":null,"item_name":"Canned tuna","base_unit":"piece","quantity_text":"6 cans","total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
kitchen-towel | Kitchen towel | roll | kitchen roll
Message: used 2 rolls of kitchen towel cleaning up the spill
Output: {"events":[{"action":"used","item_id":"kitchen-towel","item_name":"kitchen towel","base_unit":"roll","quantity_text":"2 rolls","total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
shampoo | Shampoo | ml |
Message: I'll pick up shampoo on the way home tomorrow
Output: {"events":[],"clarify":null}

Known items (id | name | base unit | aliases):
shampoo | Shampoo | ml |
Message: 2 bottles of shampoo at $4.50 each from Watsons
Output: {"events":[{"action":"bought","item_id":"shampoo","item_name":"shampoo","base_unit":"ml","quantity_text":"2 bottles","total_price":null,"currency":null,"total_price_home":null,"store":"Watsons","brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
rice | Rice | g |
Message: got bin liners at Giant, 2 packs of 30 pcs for $5.50 (U.P. $6.40)
Output: {"events":[{"action":"bought","item_id":null,"item_name":"Bin liners","base_unit":"piece","quantity_text":"2 packs of 30 pcs","total_price":5.5,"currency":"SGD","total_price_home":null,"store":"Giant","brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
dish-soap | Dishwashing liquid | ml | dish soap
body-wash | Body wash | ml | shower gel
shampoo | Shampoo | ml |
Message: finished the big bottle
Output: {"events":[],"clarify":"What did you finish: the dishwashing liquid, body wash or shampoo?"}

Known items (id | name | base unit | aliases):
(none yet)
Message: Sheng Siong trip: bread and peanut butter, $7.80 altogether
Output: {"events":[{"action":"bought","item_id":null,"item_name":"Bread","base_unit":"piece","quantity_text":null,"total_price":null,"currency":null,"total_price_home":null,"store":"Sheng Siong","brand":null,"adds_to_count":false,"expiry_text":null,"description":null},{"action":"bought","item_id":null,"item_name":"Peanut butter","base_unit":"g","quantity_text":null,"total_price":null,"currency":null,"total_price_home":null,"store":"Sheng Siong","brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
rice | Rice | g |
toilet-paper | Toilet paper | roll | loo roll, TP
Message: there's a lot of rice left, enough for the month
Output: {"events":[{"action":"still_have","item_id":"rice","item_name":"rice","base_unit":"g","quantity_text":null,"total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":null,"adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
hand-wash | Hand wash | g |
shampoo | Shampoo | ml |
Message: Hand wash stock take
4 bottles 400ml Lux white tea expires July 2028
1 bottle Dettol 250ml
Output: {"events":[{"action":"stock_count","item_id":"hand-wash","item_name":"Hand wash","base_unit":"g","quantity_text":"4 bottles 400ml","total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":"Lux","adds_to_count":false,"expiry_text":"expires July 2028","description":"white tea"},{"action":"stock_count","item_id":"hand-wash","item_name":"Hand wash","base_unit":"g","quantity_text":"1 bottle Dettol 250ml","total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":"Dettol","adds_to_count":false,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
hand-wash | Hand wash | g |
Message: I have another 3 bottles of Lux hand wash, 400g each
Output: {"events":[{"action":"stock_count","item_id":"hand-wash","item_name":"hand wash","base_unit":"g","quantity_text":"3 bottles of Lux hand wash, 400g each","total_price":null,"currency":null,"total_price_home":null,"store":null,"brand":"Lux","adds_to_count":true,"expiry_text":null,"description":null}],"clarify":null}

Known items (id | name | base unit | aliases):
rice | Rice | g |
Message: had nasi lemak for breakfast, the sambal damn shiok
Output: {"events":[],"clarify":null}
"""
