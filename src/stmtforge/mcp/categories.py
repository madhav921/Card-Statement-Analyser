"""Default merchant → category rules used by the MCP server.

The CLI pipeline reads categories from the user's ``config.yaml``. The MCP
server must also work with no project directory at all (hosted mode, or a
fresh ``pip install``), so it ships its own rules. Category names match the
ones used by the card rules in ``stmtforge-cards-db`` so reward computation
lines up with categorisation.

Order matters: the first category whose keyword matches wins.
"""

DEFAULT_CATEGORIES: dict[str, list[str]] = {
    "Payments & Transfers": [
        "payment received", "payment - thank you", "thank you for the payment",
        "bbps payment", "neft", "imps", "autopay", "auto debit payment",
        "cc payment", "upi payment received",
    ],
    "Food & Dining": [
        "swiggy", "zomato", "uber eats", "eatsure", "dominos", "domino's", "pizza hut",
        "mcdonald", "kfc", "burger king", "starbucks", "cafe coffee day", "ccd",
        "chaayos", "haldiram", "restaurant", "cafe", "dineout", "eazydiner",
        "barbeque nation", "subway",
    ],
    "Groceries": [
        "bigbasket", "blinkit", "metro cash", "zepto", "instamart", "dmart", "jiomart",
        "more retail", "reliance fresh", "spencer", "nature's basket",
        "grofers", "supermarket", "kirana",
    ],
    "Transport": [
        "uber", "ola", "rapido", "namma yatri", "blusmart", "metro",
        "fastag", "parking", "redbus",
    ],
    "Travel": [
        "makemytrip", "goibibo", "cleartrip", "yatra", "ixigo", "easemytrip",
        "irctc", "indigo", "air india", "vistara", "akasa", "spicejet",
        "airbnb", "booking.com", "agoda", "oyo", "taj hotels", "marriott",
        "airport", "airline", "hotel",
    ],
    "Fuel": [
        "petrol", "fuel", "hpcl", "bpcl", "indian oil", "iocl", "shell",
        "nayara", "hp pay",
    ],
    "Subscriptions": [
        "netflix", "spotify", "youtube premium", "google one", "icloud",
        "prime video", "amazon prime", "disney", "hotstar", "jiocinema",
        "sonyliv", "zee5", "chatgpt", "openai", "anthropic", "claude.ai",
        "github", "notion", "microsoft 365", "adobe",
    ],
    "Shopping": [
        "amazon", "amzn", "flipkart", "myntra", "ajio", "nykaa", "meesho",
        "tata cliq", "tatacliq", "croma", "reliance digital", "decathlon",
        "ikea", "lenskart", "firstcry", "shoppers stop", "lifestyle",
        "westside", "zara", "h&m", "uniqlo", "apple",
    ],
    "Entertainment": [
        "bookmyshow", "pvr", "inox", "cinepolis", "district", "paytm insider",
        "steam", "playstation", "xbox",
    ],
    "Utilities": [
        "electricity", "bescom", "tata power", "adani electricity", "msedcl",
        "broadband", "airtel", "jio", "vodafone", "vi ", "bsnl", "act fibernet",
        "water bill", "gas bill", "indane", "piped gas", "dth", "tata play",
        "recharge", "bill payment", "googlepay", "google pay",
    ],
    "Health": [
        "pharmacy", "apollo", "medplus", "1mg", "pharmeasy", "netmeds",
        "practo", "hospital", "clinic", "diagnostic", "healthians", "cult.fit",
        "cultfit",
    ],
    "Insurance": [
        "insurance", "lic ", "policybazaar", "acko", "digit insurance",
        "hdfc ergo", "icici lombard", "star health",
    ],
    "Education": [
        "udemy", "coursera", "byju", "unacademy", "school", "college",
        "university", "tuition",
    ],
    "Rent": ["rent", "nobroker", "cred rent", "housing.com"],
    "EMI & Fees": [
        "emi", "interest", "finance charge", "late fee", "annual fee",
        "joining fee", "gst", "igst", "cgst", "sgst", "processing fee",
        "overlimit",
    ],
    "_default": "Others",
}


def default_category_config() -> dict:
    """Return a config dict shaped like ``config.yaml`` for :class:`Categorizer`."""
    return {"categories": {k: (list(v) if isinstance(v, list) else v)
                           for k, v in DEFAULT_CATEGORIES.items()}}
