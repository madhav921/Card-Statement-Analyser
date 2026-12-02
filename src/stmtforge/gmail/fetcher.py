"""Gmail message fetcher - downloads credit card statement PDFs."""

import base64
import re
from datetime import datetime, timedelta
from pathlib import Path

from stmtforge.utils.config import load_config, resolve_path
from stmtforge.utils.hashing import content_hash
from stmtforge.utils.logging_config import get_logger
from stmtforge.utils.scope_filter import (
    is_irrelevant_filename,
    is_irrelevant_statement_text,
    extract_pdf_preview_text,
)
from stmtforge.gmail.auth import get_gmail_service
from stmtforge.gmail.rules import GmailRules
from stmtforge.database.db import Database

logger = get_logger("gmail.fetcher")


class GmailFetcher(GmailRules):
    """Fetches credit card statement emails and downloads PDF attachments."""

    def __init__(self, db: Database = None):
        super().__init__(load_config())
        self.service = None
        self.db = db or Database()
        self.raw_pdf_dir = resolve_path(self.config["data"]["raw_pdfs"])
        self.raw_pdf_dir.mkdir(parents=True, exist_ok=True)

    def _ensure_service(self):
        if self.service is None:
            self.service = get_gmail_service()

    def build_query(self, start_date: str = None, end_date: str = None) -> str:
        """Build Gmail search query dynamically."""
        search_config = self.gmail_config["search"]

        # Determine date range
        if start_date is None:
            last_fetch = self.db.get_last_fetch_date()
            if last_fetch:
                # Incremental: from last fetch minus some overlap
                lookback = search_config.get("incremental_lookback_days", 45)
                dt = datetime.strptime(last_fetch, "%Y-%m-%d") - timedelta(days=lookback)
                start_date = dt.strftime("%Y/%m/%d")
            else:
                # Initial fetch from configured start date
                initial = search_config.get("initial_start_date", "2024-06-01")
                start_date = initial.replace("-", "/")

        if end_date is None:
            end_date = datetime.now().strftime("%Y/%m/%d")

        # Build keyword clause
        keyword_clause = self.keyword_clause()

        # Build query
        query_parts = [
            f"after:{start_date}",
            f"before:{end_date}",
            "has:attachment",
            "filename:pdf",
            f"({keyword_clause})",
        ]

        query = " ".join(query_parts)
        logger.info(f"Gmail search query: {query}")
        return query

    def fetch_messages(self, query: str = None) -> list:
        """Fetch matching messages from Gmail."""
        self._ensure_service()

        if query is None:
            query = self.build_query()

        messages = []
        page_token = None

        while True:
            try:
                result = self.service.users().messages().list(
                    userId="me",
                    q=query,
                    pageToken=page_token,
                    maxResults=100,
                ).execute()

                batch = result.get("messages", [])
                messages.extend(batch)
                logger.info(f"Fetched {len(batch)} message IDs (total: {len(messages)})")

                page_token = result.get("nextPageToken")
                if not page_token:
                    break
            except Exception as e:
                logger.error(f"Error fetching messages: {e}")
                break

        logger.info(f"Total messages found: {len(messages)}")
        return messages

    def download_attachments(self, messages: list = None) -> list:
        """Download PDF attachments from messages. Returns list of downloaded file paths."""
        self._ensure_service()

        if messages is None:
            messages = self.fetch_messages()

        downloaded_files = []
        processed_msg_ids = self.db.get_processed_message_ids()

        for msg_info in messages:
            msg_id = msg_info["id"]

            # Skip already processed messages
            if msg_id in processed_msg_ids:
                logger.debug(f"Skipping already processed message: {msg_id}")
                continue

            try:
                msg = self.service.users().messages().get(
                    userId="me", id=msg_id, format="full"
                ).execute()
            except Exception as e:
                logger.error(f"Error fetching message {msg_id}: {e}")
                continue

            headers = msg.get("payload", {}).get("headers", [])
            sender = self._extract_sender_email(headers)
            email_date = self._extract_date(headers)
            email_subject = self._extract_subject(headers)
            snippet = msg.get("snippet", "")

            # Check allowed senders
            if not self._is_allowed_sender(sender):
                logger.debug(f"Sender not in allowed list: {sender}")
                self.db.record_message(msg_id, sender, email_date, "skipped_sender",
                                       email_subject=email_subject)
                continue

            # Filter out non-credit-card emails (savings, loans, etc.)
            if not self._is_credit_card_email(email_subject, snippet):
                logger.debug(f"Not a CC statement: {email_subject}")
                self.db.record_message(msg_id, sender, email_date, "skipped_not_cc",
                                       email_subject=email_subject)
                continue

            # Find PDF attachments
            parts = self._get_all_parts(msg.get("payload", {}))
            pdf_found = False

            for part in parts:
                filename = part.get("filename", "")
                if not filename.lower().endswith(".pdf"):
                    continue

                # Skip irrelevant PDF attachments by filename
                if self._is_irrelevant_attachment(filename):
                    logger.debug(f"Skipping irrelevant attachment: {filename}")
                    continue

                attachment_id = part.get("body", {}).get("attachmentId")
                if not attachment_id:
                    continue

                # Download attachment
                try:
                    att = self.service.users().messages().attachments().get(
                        userId="me", messageId=msg_id, id=attachment_id
                    ).execute()
                except Exception as e:
                    logger.error(f"Error downloading attachment {filename} from {msg_id}: {e}")
                    continue

                data = base64.urlsafe_b64decode(att["data"])
                file_hash = content_hash(data)

                # Check if this file was already downloaded (by hash)
                if self.db.is_file_processed(file_hash):
                    logger.debug(f"File already processed (hash match): {filename}")
                    continue

                # Determine bank and card name
                bank = self._identify_bank(sender, filename, email_subject)
                card_name = self._identify_card_name(email_subject, filename)

                # Enforce project scope: reject debit/savings/newsletter/non-statement PDFs.
                if is_irrelevant_filename(filename, bank):
                    logger.info(f"Skipping out-of-scope attachment by filename: {filename}")
                    continue

                preview_text = extract_pdf_preview_text(pdf_bytes=data, max_pages=2)
                if is_irrelevant_statement_text(preview_text):
                    logger.info(f"Skipping out-of-scope attachment by content: {filename}")
                    continue

                # Fallback: infer from card identifier patterns if bank unresolved
                if bank == "unknown":
                    inferred_card_name, inferred_bank = self._identify_card_info(
                        email_subject, filename
                    )
                    if inferred_bank:
                        bank = inferred_bank
                    if not card_name and inferred_card_name:
                        card_name = inferred_card_name

                # Parse year/month from email date
                try:
                    dt = datetime.strptime(email_date, "%Y-%m-%d")
                    ym = dt.strftime("%Y_%m")
                except ValueError:
                    ym = datetime.now().strftime("%Y_%m")

                save_dir = self.raw_pdf_dir / bank / ym
                save_dir.mkdir(parents=True, exist_ok=True)

                # Sanitize filename
                safe_name = re.sub(r'[<>:"/\\|?*]', "_", filename)
                save_path = save_dir / safe_name

                # Handle filename collision
                counter = 1
                while save_path.exists():
                    stem = save_path.stem
                    save_path = save_dir / f"{stem}_{counter}.pdf"
                    counter += 1

                with open(save_path, "wb") as f:
                    f.write(data)

                logger.info(f"Downloaded: {save_path} (bank={bank}, card={card_name}, hash={file_hash[:12]})")
                downloaded_files.append({
                    "path": str(save_path),
                    "bank": bank,
                    "card_name": card_name,
                    "filename": safe_name,
                    "sender": sender,
                    "email_date": email_date,
                    "email_subject": email_subject,
                    "message_id": msg_id,
                    "file_hash": file_hash,
                })
                pdf_found = True

            status = "downloaded" if pdf_found else "no_pdf"
            self.db.record_message(msg_id, sender, email_date, status,
                                   email_subject=email_subject)

        logger.info(f"Downloaded {len(downloaded_files)} new PDF(s)")
        return downloaded_files

    def run(self) -> list:
        """Execute the full fetch pipeline. Returns list of downloaded file info dicts."""
        logger.info("Starting Gmail fetch...")
        messages = self.fetch_messages()
        downloaded = self.download_attachments(messages)
        if downloaded:
            self.db.update_last_fetch_date(datetime.now().strftime("%Y-%m-%d"))
        logger.info(f"Gmail fetch complete. {len(downloaded)} new file(s) downloaded.")
        return downloaded
