"""Statement-email rules shared by the local Gmail fetcher and StmtForge Cloud.

Pure functions of the config (no Gmail client, no database), so the same
logic decides which emails and attachments count as credit card statements
wherever the fetch runs.
"""

import re
from datetime import datetime

from stmtforge.utils.logging_config import get_logger
from stmtforge.utils.scope_filter import is_irrelevant_filename

logger = get_logger("gmail.rules")


class GmailRules:
    def __init__(self, config: dict):
        self.config = config
        self.gmail_config = config["gmail"]
        self.card_identifiers = config.get("parsers", {}).get("card_identifiers", {})

    def keyword_clause(self) -> str:
        keywords = self.gmail_config["search"].get("keywords", ["credit card statement"])
        return " OR ".join(f'"{kw}"' for kw in keywords)

    def headers_info(self, msg: dict) -> dict:
        headers = msg.get("payload", {}).get("headers", [])
        return {"sender": self._extract_sender_email(headers),
                "date": self._extract_date(headers),
                "subject": self._extract_subject(headers),
                "snippet": msg.get("snippet", "")}

    def _identify_bank(self, sender_email: str, filename: str, subject: str = "") -> str:
        """Identify bank from sender email, filename, or subject."""
        parser_config = self.config.get("parsers", {})

        # Check email-to-bank mapping
        email_map = parser_config.get("email_to_bank", {})
        sender_lower = sender_email.lower()
        for pattern, bank in email_map.items():
            if pattern.lower() in sender_lower:
                return bank

        # Check filename-to-bank mapping
        filename_map = parser_config.get("filename_to_bank", {})
        combined = f"{filename} {subject}".lower()
        for pattern, bank in filename_map.items():
            if pattern.lower() in combined:
                return bank

        return "unknown"

    def _identify_card_info(self, subject: str, filename: str) -> tuple[str | None, str | None]:
        """Identify card name and inferred bank from subject/filename patterns."""
        search_text = f"{subject} {filename}".lower()
        for pattern, info in self.card_identifiers.items():
            if pattern.lower() in search_text:
                if isinstance(info, dict):
                    return info.get("card_name"), info.get("bank")
                return info, None
        return None, None

    def _extract_sender_email(self, headers: list) -> str:
        """Extract sender email from message headers."""
        for header in headers:
            if header["name"].lower() == "from":
                value = header["value"]
                match = re.search(r"<([^>]+)>", value)
                if match:
                    return match.group(1)
                return value.strip()
        return ""

    def _is_allowed_sender(self, sender_email: str) -> bool:
        """Check if sender is from an allowed domain."""
        allowed_domains = self.gmail_config.get("allowed_sender_domains", [])
        if not allowed_domains:
            return True  # Empty list means accept all

        sender_lower = sender_email.lower()
        return any(domain.lower() in sender_lower for domain in allowed_domains)

    def _extract_subject(self, headers: list) -> str:
        """Extract email subject from message headers."""
        for header in headers:
            if header["name"].lower() == "subject":
                return header["value"].strip()
        return ""

    def _identify_card_name(self, subject: str, filename: str) -> str | None:
        """Identify the specific credit card name from email subject or filename."""
        search_text = f"{subject} {filename}".lower()
        for pattern, info in self.card_identifiers.items():
            if pattern.lower() in search_text:
                return info.get("card_name") if isinstance(info, dict) else info
        return None

    def _is_credit_card_email(self, subject: str, snippet: str = "") -> bool:
        """Check if an email is a credit card statement (not savings/current account)."""
        exclude_keywords = self.gmail_config.get("search", {}).get("exclude_keywords", [])
        combined = f"{subject} {snippet}".lower()
        for kw in exclude_keywords:
            if kw.lower() in combined:
                logger.debug(f"Excluded (matched '{kw}'): {subject}")
                return False
        return True

    def _is_irrelevant_attachment(self, filename: str) -> bool:
        """Check if a PDF attachment filename matches irrelevant patterns."""
        return is_irrelevant_filename(filename, "unknown")

    def _extract_date(self, headers: list) -> str:
        """Extract date from message headers."""
        for header in headers:
            if header["name"].lower() == "date":
                raw = header["value"]
                # Try common date formats
                for fmt in [
                    "%a, %d %b %Y %H:%M:%S %z",
                    "%d %b %Y %H:%M:%S %z",
                    "%a, %d %b %Y %H:%M:%S %Z",
                ]:
                    try:
                        dt = datetime.strptime(raw.strip(), fmt)
                        return dt.strftime("%Y-%m-%d")
                    except ValueError:
                        continue
                # Fallback: extract date portion
                match = re.search(r"(\d{1,2}\s+\w+\s+\d{4})", raw)
                if match:
                    try:
                        dt = datetime.strptime(match.group(1), "%d %b %Y")
                        return dt.strftime("%Y-%m-%d")
                    except ValueError:
                        pass
        return datetime.now().strftime("%Y-%m-%d")

    def _get_all_parts(self, payload: dict) -> list:
        """Recursively get all parts from a message payload."""
        parts = []
        if "parts" in payload:
            for part in payload["parts"]:
                parts.extend(self._get_all_parts(part))
        else:
            parts.append(payload)
        return parts

