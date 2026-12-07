"""Size limits, in one place, for what people can name and teach and what is stored."""

MAX_SLUG = 40  # keeps "a:<action>:<item_id>" button data under Telegram's 64 bytes
MAX_NAME_LENGTH = 60  # an item's name
MAX_ALIASES = 30  # other names one item can have
MAX_ALIAS_LENGTH = 40
MAX_BRANDS = 20  # brands remembered on one item
MAX_BRAND_LENGTH = 30
MAX_DESCRIPTION_LENGTH = 40  # "pink", "green tea fragrance"
MAX_STORE_LENGTH = 40
MAX_BUTTON_NAME = 30
MAX_RAW_TEXT = 4096  # the longest a Telegram message can be: the whole message is kept
MAX_PACKS = 1000  # more in one entry is taken for a typo (a phone number, a price without its $)
