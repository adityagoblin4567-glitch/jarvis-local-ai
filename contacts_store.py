import csv
import difflib
import os
import re

from jarvis_config import get_env

CONTACTS_CSV = os.path.join(os.path.dirname(__file__), "contacts.csv")
DEFAULT_COUNTRY_CODE = get_env("DEFAULT_COUNTRY_CODE", "91").strip().lstrip("+") or "91"

# Optional nicknames if a contact is saved under a different name in Google Contacts
ALIASES = {
    # "mom": "Sunita",
}

_CACHE = None


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        digits = DEFAULT_COUNTRY_CODE + digits
    return digits


def load_contacts(force: bool = False) -> list[dict]:
    global _CACHE
    if _CACHE is not None and not force:
        return _CACHE

    entries = []
    if not os.path.exists(CONTACTS_CSV):
        _CACHE = entries
        return entries

    with open(CONTACTS_CSV, mode="r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        phone_cols = [h for h in headers if "phone" in h.lower() and ("value" in h.lower() or "mobile" in h.lower())]
        email_cols = [h for h in headers if "e-mail" in h.lower() and "value" in h.lower()]

        for row in reader:
            parts = [
                (row.get("First Name") or row.get("Given Name") or "").strip(),
                (row.get("Middle Name") or row.get("Additional Name") or "").strip(),
                (row.get("Last Name") or row.get("Family Name") or "").strip(),
            ]
            name = " ".join(p for p in parts if p) or (row.get("Name") or "").strip()
            nickname = (row.get("Nickname") or "").strip()
            if not name:
                name = nickname
            if not name:
                continue

            phones = []
            for col in phone_cols:
                cell = (row.get(col) or "").strip()
                for part in cell.split(":::"):
                    num = normalize_phone(part)
                    if len(num) >= 10 and num not in phones:
                        phones.append(num)

            emails = []
            for col in email_cols:
                cell = (row.get(col) or "").strip()
                for part in cell.split(":::"):
                    em = part.strip()
                    if "@" in em and em not in emails:
                        emails.append(em)

            if phones or emails:
                entries.append({
                    "name": name,
                    "nickname": nickname,
                    "phone": phones[0] if phones else "",
                    "email": emails[0] if emails else "",
                })

    _CACHE = entries
    return entries


def find_contacts(query: str, require_phone: bool = True, limit: int = 5) -> list[dict]:
    contacts = load_contacts()
    q = (query or "").strip().lower()
    if not q:
        return []
    q = ALIASES.get(q, q).lower()

    pool = [c for c in contacts if (c["phone"] if require_phone else True)]
    if not pool:
        return []

    # 1. Exact match on full name or nickname
    exact = [c for c in pool if c["name"].lower() == q or c["nickname"].lower() == q]
    if exact:
        return exact[:limit]

    # 2. Substring match (e.g. "rahul" -> "Rahul Sharma")
    sub = [c for c in pool if q in c["name"].lower() or (c["nickname"] and q in c["nickname"].lower())]
    if sub:
        return sub[:limit]

    # 3. Fuzzy match for minor typos
    names = [c["name"].lower() for c in pool]
    close = difflib.get_close_matches(q, names, n=limit, cutoff=0.6)
    return [c for c in pool if c["name"].lower() in close][:limit]


if __name__ == "__main__":
    all_c = load_contacts(force=True)
    with_phone = [c for c in all_c if c["phone"]]
    print(f"Loaded {len(all_c)} contacts ({len(with_phone)} with phone numbers) from {CONTACTS_CSV}")
    q = input("Test search a name: ").strip()
    for m in find_contacts(q):
        print(f"  - {m['name']} | {m['phone']} | {m['email']}")
