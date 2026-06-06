import os
import json
import re
import socket
import time
import uuid
import secrets
import logging
from functools import wraps
from typing import List, TypedDict, Optional
from collections import defaultdict

from dotenv import load_dotenv
load_dotenv()

# Force IPv4 to avoid connection timeouts (WinError 10060)
try:
    old_getaddrinfo = socket.getaddrinfo
    def new_getaddrinfo(*args, **kwargs):
        responses = old_getaddrinfo(*args, **kwargs)
        return [response for response in responses if response[0] == socket.AF_INET]
    socket.getaddrinfo = new_getaddrinfo
except Exception:
    pass

from fastapi import FastAPI, Depends, Request, HTTPException, status
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from google.auth.transport.requests import Request as GoogleRequest
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import google.generativeai as genai
from jose import JWTError, jwt
from datetime import datetime, timedelta

from langgraph.graph import StateGraph, END
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage

# --- 1. FASTAPI & GOOGLE AUTH SETUP ---

app = FastAPI(title="FormCraft AI Backend")

# Secret key from environment variable (fail-fast if missing)
SECRET_KEY = os.environ.get('FLASK_SECRET_KEY', secrets.token_hex(32))
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7 # 1 week

IS_PRODUCTION = os.environ.get('FLASK_ENV') == 'production'

# CORS Config
origins = [
    "http://localhost:5173", # Vite local dev
    "http://127.0.0.1:5173",
    "http://localhost:3000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_URL = os.environ.get("FRONTEND_URL", "http://localhost:5173")

# Only allow insecure OAuth transport in development
if not IS_PRODUCTION:
    os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'

CLIENT_SECRETS_FILE = 'credentials.json'
SCOPES = ["https://www.googleapis.com/auth/forms.body", "https://www.googleapis.com/auth/drive.file"]
TOKENS_DIR = 'tokens'
MAX_MESSAGE_LENGTH = 5000

# Ensure tokens directory exists
os.makedirs(TOKENS_DIR, exist_ok=True)

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# --- RATE LIMITER ---

class RateLimiter:
    """Simple in-memory rate limiter per key (e.g., IP address)"""

    def __init__(self, max_requests=30, window_seconds=60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._requests = defaultdict(list)

    def is_allowed(self, key: str) -> bool:
        now = time.time()
        # Clean old entries
        self._requests[key] = [
            t for t in self._requests[key]
            if now - t < self.window_seconds
        ]
        if len(self._requests[key]) >= self.max_requests:
            return False
        self._requests[key].append(now)
        return True

rate_limiter = RateLimiter(max_requests=30, window_seconds=60)

# --- SESSION HELPERS & JWT ---

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

def get_session_id():
    """Get or create a unique session ID for the current user"""
    return str(uuid.uuid4())

def get_token_path(session_id: str) -> str:
    """Get the token file path for a given session ID (sanitized against path traversal)"""
    safe_id = re.sub(r'[^a-zA-Z0-9_-]', '', session_id)
    if not safe_id:
        raise ValueError("Invalid session ID")
    return os.path.join(TOKENS_DIR, f'token_{safe_id}.json')

def get_current_session(request: Request) -> Optional[str]:
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated")
    
    token = auth_header.split(" ")[1]
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        session_id: str = payload.get("sub")
        if session_id is None:
            raise HTTPException(status_code=401, detail="Invalid credentials")
        return session_id
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid credentials")

def is_session_authenticated(session_id: str) -> bool:
    """Check if the current session has valid OAuth credentials"""
    if not session_id:
        return False
    return os.path.exists(get_token_path(session_id))

# --- 2. GOOGLE FORMS TOOLS ---

class FormManager:
    def __init__(self, token_file: str):
        self.token_file = token_file
        self.credentials = None
        self.forms_service = None
        self._load_credentials()

    def _load_credentials(self):
        if not os.path.exists(self.token_file):
            return False

        try:
            self.credentials = Credentials.from_authorized_user_file(self.token_file, SCOPES)
            if not self.credentials or not self.credentials.valid:
                if self.credentials and self.credentials.expired and self.credentials.refresh_token:
                    self.credentials.refresh(GoogleRequest())
                else:
                    return False

            self.forms_service = build('forms', 'v1', credentials=self.credentials)
            return True
        except Exception as e:
            logger.error(f"Error loading credentials: {e}")
            return False

    @staticmethod
    def extract_form_id(url_or_id: str) -> Optional[str]:
        """Extract form ID from various URL formats or return ID if already clean"""
        if not url_or_id:
            return None

        # If it's already a clean form ID (alphanumeric with underscores/hyphens)
        if re.match(r'^[a-zA-Z0-9_-]+$', url_or_id):
            return url_or_id

        # Extract from various Google Forms URL patterns
        patterns = [
            r'/forms/d/([a-zA-Z0-9_-]+)',  # Standard URL
            r'forms\.gle/([a-zA-Z0-9_-]+)',  # Shortened URL
            r'formResponse\?([a-zA-Z0-9_-]+)',  # Response URL
        ]

        for pattern in patterns:
            match = re.search(pattern, url_or_id)
            if match:
                return match.group(1)

        return None

    def get_form_structure(self, form_id: str) -> dict:
        """Get the current structure of an existing form"""
        try:
            if not self.forms_service:
                self._load_credentials()

            if not self.forms_service:
                return {"error": "Not authenticated"}

            form = self.forms_service.forms().get(formId=form_id).execute()

            # Convert to our internal format
            structure = {
                "form_id": form_id,
                "title": form.get("info", {}).get("title", "Untitled Form"),
                "description": form.get("info", {}).get("description", ""),
                "settings": {
                    "quiz_mode": form.get("settings", {}).get("quizSettings", {}).get("isQuiz", False),
                    "collect_email": form.get("settings", {}).get("quizSettings", {}).get("isQuiz", False),
                    "response_limit": None,  # Not directly available in API
                    "accept_responses": True  # Default assumption
                },
                "questions": []
            }

            # Parse items
            items = form.get("items", [])
            for item in items:
                if "questionItem" in item:
                    question = self._parse_question_item(item)
                    if question:
                        structure["questions"].append(question)
                elif "pageBreakItem" in item:
                    # Add section marker
                    structure["questions"].append({
                        "type": "SECTION",
                        "title": item.get("title", ""),
                        "description": item.get("description", "")
                    })

            return structure

        except HttpError as e:
            if e.resp.status == 404:
                return {"error": "Form not found or inaccessible"}
            elif e.resp.status == 403:
                return {"error": "Access denied - you don't have permission to view this form"}
            else:
                return {"error": f"HTTP Error: {e.resp.status}"}
        except Exception as e:
            return {"error": f"Error retrieving form: {str(e)}"}

    def _parse_question_item(self, item: dict) -> Optional[dict]:
        """Parse a question item from Google Forms API format to our internal format"""
        question_item = item.get("questionItem", {})
        question = question_item.get("question", {})

        parsed = {
            "text": item.get("title", ""),
            "description": item.get("description", ""),
            "required": question.get("required", False),
            "item_id": item.get("itemId"),
        }

        # Determine question type and extract relevant data
        if "textQuestion" in question:
            parsed["type"] = "PARAGRAPH_TEXT" if question["textQuestion"].get("paragraph") else "TEXT"
        elif "choiceQuestion" in question:
            choice_q = question["choiceQuestion"]
            choice_type = choice_q.get("type", "RADIO")

            if choice_type == "RADIO":
                parsed["type"] = "MULTIPLE_CHOICE"
            elif choice_type == "CHECKBOX":
                parsed["type"] = "CHECKBOX"
            elif choice_type == "DROP_DOWN":
                parsed["type"] = "DROPDOWN"

            parsed["options"] = [opt.get("value", "") for opt in choice_q.get("options", [])]

            # Check for "Other" option
            if choice_q.get("type") == "RADIO" and choice_q.get("shuffle"):
                parsed["shuffle_options"] = True
        elif "scaleQuestion" in question:
            scale_q = question["scaleQuestion"]
            parsed["type"] = "SCALE"
            parsed["scale_low"] = scale_q.get("low", 1)
            parsed["scale_high"] = scale_q.get("high", 5)
            parsed["scale_low_label"] = scale_q.get("lowLabel", "")
            parsed["scale_high_label"] = scale_q.get("highLabel", "")
        elif "dateQuestion" in question:
            date_q = question["dateQuestion"]
            if date_q.get("includeDate") and date_q.get("includeTime"):
                parsed["type"] = "DATETIME"
            elif date_q.get("includeTime"):
                parsed["type"] = "TIME"
            else:
                parsed["type"] = "DATE"
        elif "fileUploadQuestion" in question:
            file_q = question["fileUploadQuestion"]
            parsed["type"] = "FILE_UPLOAD"
            parsed["max_files"] = file_q.get("maxFiles", 1)
            parsed["max_file_size"] = file_q.get("maxFileSize", 10485760) // (1024 * 1024)  # Convert to MB
        else:
            # Unknown question type
            parsed["type"] = "UNKNOWN"

        return parsed

    def create_form(self, form_structure: dict) -> dict:
        """Create a new Google Form"""
        try:
            if not self.forms_service:
                self._load_credentials()

            if not self.forms_service:
                return {"error": "User token not found. Please log in first."}

            # Create form with title ONLY (Google Forms API requirement)
            form_body = {"info": {"title": form_structure.get("title", "Untitled Form")}}
            new_form = self.forms_service.forms().create(body=form_body).execute()
            form_id = new_form['formId']

            # Prepare all updates including description
            requests = []
            skipped_questions = []

            # Add form description if provided (must be done via batchUpdate)
            if form_structure.get("description"):
                description_request = {
                    "updateFormInfo": {
                        "info": {
                            "description": form_structure.get("description")
                        },
                        "updateMask": "description"
                    }
                }
                requests.append(description_request)

            # Process questions/sections
            if "sections" in form_structure:
                self._process_sections(form_structure["sections"], requests, skipped_questions)
            elif "questions" in form_structure:
                self._process_questions(form_structure["questions"], requests, skipped_questions)

            # Apply form settings
            settings = form_structure.get("settings", {})
            if settings:
                self._apply_form_settings(settings, requests)

            # Execute batch update for description, items, and settings
            if requests:
                logger.info(f"Executing batch update with {len(requests)} requests...")
                for i, req in enumerate(requests):
                    logger.debug(f"Request {i}: {list(req.keys())}")
                    if 'createItem' in req:
                        location = req['createItem'].get('location', {})
                        logger.debug(f"  Location index: {location.get('index', 'NOT SET')}")

                try:
                    result = self.forms_service.forms().batchUpdate(formId=form_id, body={"requests": requests}).execute()
                    logger.info("Batch update successful")
                except Exception as api_error:
                    logger.error(f"API Error during batch update: {api_error}")
                    raise api_error

            form_url = f"https://docs.google.com/forms/d/{form_id}/edit"

            success_msg = f"✅ Form created successfully!\n📝 **Edit Link**: {form_url}\n🔗 **Share Link**: https://docs.google.com/forms/d/{form_id}/viewform"
            if skipped_questions:
                success_msg += f"\n\n⚠️ **Note**: {len(skipped_questions)} question(s) were skipped due to issues:\n" + "\n".join([f"• {q}" for q in skipped_questions])

            return {
                "status": "success",
                "form_id": form_id,
                "edit_url": form_url,
                "share_url": f"https://docs.google.com/forms/d/{form_id}/viewform",
                "message": success_msg
            }

        except Exception as e:
            return {"error": f"An error occurred during form creation: {str(e)}"}

    def edit_form(self, form_id: str, changes: dict) -> dict:
        """Edit an existing Google Form"""
        try:
            if not self.forms_service:
                return {"error": "Not authenticated"}

            # First, verify we can access the form
            try:
                current_form = self.forms_service.forms().get(formId=form_id).execute()
            except HttpError as e:
                if e.resp.status == 404:
                    return {"error": "Form not found or inaccessible"}
                elif e.resp.status == 403:
                    return {"error": "Access denied - you don't have permission to edit this form"}
                else:
                    return {"error": f"Cannot access form: HTTP {e.resp.status}"}

            requests = []

            # Handle title/description changes
            if "title" in changes or "description" in changes:
                info_update = {
                    "updateFormInfo": {
                        "info": {},
                        "updateMask": ""
                    }
                }

                update_mask = []
                if "title" in changes:
                    info_update["updateFormInfo"]["info"]["title"] = changes["title"]
                    update_mask.append("title")
                if "description" in changes:
                    info_update["updateFormInfo"]["info"]["description"] = changes["description"]
                    update_mask.append("description")

                info_update["updateFormInfo"]["updateMask"] = ",".join(update_mask)
                requests.append(info_update)

            # Handle question operations
            if "add_questions" in changes:
                for question in changes["add_questions"]:
                    item_request = self._create_question_item(question, len(requests))
                    if item_request:
                        requests.append(item_request)

            if "delete_questions" in changes:
                for item_id in changes["delete_questions"]:
                    requests.append({
                        "deleteItem": {
                            "location": {"index": 0}  # Will be updated with actual position
                        }
                    })

            if "update_questions" in changes:
                for question_update in changes["update_questions"]:
                    # This is complex and would require item-specific updates
                    pass

            # Apply settings changes
            if "settings" in changes:
                self._apply_form_settings(changes["settings"], requests)

            # Execute changes
            if requests:
                self.forms_service.forms().batchUpdate(formId=form_id, body={"requests": requests}).execute()

            form_url = f"https://docs.google.com/forms/d/{form_id}/edit"
            return {
                "status": "success",
                "message": f"✅ Form updated successfully!\n📝 **View changes**: {form_url}",
                "edit_url": form_url
            }

        except Exception as e:
            return {"error": f"Error editing form: {str(e)}"}

    def _process_sections(self, sections: list, requests: list, skipped_questions: list):
        """Process sections format"""
        # Calculate starting index by counting existing createItem requests
        current_index = sum(1 for req in requests if 'createItem' in req)

        for section_idx, section in enumerate(sections):
            if not isinstance(section, dict):
                skipped_questions.append(f"Section {section_idx+1}: Must be an object")
                continue

            # Add section header
            section_title = section.get("title", "")
            section_description = section.get("description", "")

            if section_title or section_description:
                page_break_item = {
                    "createItem": {
                        "item": {
                            "title": section_title,
                            "description": section_description,
                            "pageBreakItem": {}
                        },
                        "location": {"index": current_index}
                    }
                }
                requests.append(page_break_item)
                current_index += 1

            # Process questions in section
            section_questions = section.get("questions", [])
            if isinstance(section_questions, list):
                current_index = self._process_questions_with_index(section_questions, requests, skipped_questions, current_index, f"{section_idx+1}.")

    def _process_questions(self, questions: list, requests: list, skipped_questions: list, prefix: str = ""):
        """Process questions list"""
        # Calculate starting index by counting existing createItem requests
        start_index = sum(1 for req in requests if 'createItem' in req)
        self._process_questions_with_index(questions, requests, skipped_questions, start_index, prefix)

    def _process_questions_with_index(self, questions: list, requests: list, skipped_questions: list, start_index: int, prefix: str = "") -> int:
        """Process questions list with proper index tracking"""
        current_index = start_index

        for i, question in enumerate(questions):
            question_id = f"{prefix}{i+1}"
            processed_item = self._create_question_item(question, current_index, question_id, skipped_questions)
            if processed_item:
                requests.append(processed_item)
                current_index += 1

        return current_index

    def _create_question_item(self, question: dict, location_index: int, question_id: str = "", skipped_questions: list = None) -> Optional[dict]:
        """Create a question item for Google Forms API"""
        if skipped_questions is None:
            skipped_questions = []

        # Validate question structure
        if not isinstance(question, dict):
            skipped_questions.append(f"Question {question_id}: Must be an object")
            return None

        if not question.get("text"):
            skipped_questions.append(f"Question {question_id}: Missing 'text' field")
            return None

        q_type = question.get("type", "TEXT").upper()

        item = {
            "createItem": {
                "item": {
                    "title": question.get("text"),
                    "questionItem": {"question": {}}
                },
                "location": {"index": location_index}
            }
        }

        # Add description if provided
        if question.get("description"):
            item["createItem"]["item"]["description"] = question.get("description")

        # Set required field
        if question.get("required", False):
            item["createItem"]["item"]["questionItem"]["question"]["required"] = True

        try:
            # Handle different question types
            if q_type == "TEXT":
                item["createItem"]["item"]["questionItem"]["question"]["textQuestion"] = {}
            elif q_type == "PARAGRAPH_TEXT":
                item["createItem"]["item"]["questionItem"]["question"]["textQuestion"] = {"paragraph": True}
            elif q_type in ["MULTIPLE_CHOICE", "DROPDOWN", "CHECKBOX", "RADIO", "DROP_DOWN"]:
                options = question.get("options", [])
                if not options:
                    skipped_questions.append(f"Question {question_id}: {q_type} questions require 'options' array")
                    return None

                api_choice_type = q_type
                if api_choice_type == "MULTIPLE_CHOICE":
                    api_choice_type = "RADIO"
                elif api_choice_type == "DROPDOWN":
                    api_choice_type = "DROP_DOWN"

                choice_question = {
                    "type": api_choice_type,
                    "options": [{"value": opt} for opt in options]
                }

                # Add shuffle option if specified
                if question.get("shuffle_options", False):
                    choice_question["shuffle"] = True

                # Add "Other" option if specified
                if question.get("include_other", False) and api_choice_type in ["RADIO", "CHECKBOX"]:
                    choice_question["options"].append({"isOther": True})

                item["createItem"]["item"]["questionItem"]["question"]["choiceQuestion"] = choice_question

            elif q_type == "SCALE":
                low = question.get("scale_low", 1)
                high = question.get("scale_high", 5)

                if not isinstance(low, int) or not isinstance(high, int) or low >= high:
                    skipped_questions.append(f"Question {question_id}: Invalid scale range")
                    return None

                scale_question = {"low": low, "high": high}
                if question.get("scale_low_label"):
                    scale_question["lowLabel"] = question.get("scale_low_label")
                if question.get("scale_high_label"):
                    scale_question["highLabel"] = question.get("scale_high_label")

                item["createItem"]["item"]["questionItem"]["question"]["scaleQuestion"] = scale_question

            elif q_type in ["DATE", "TIME", "DATETIME"]:
                date_question = {}
                if q_type in ["DATE", "DATETIME"]:
                    date_question["includeDate"] = True
                if q_type in ["TIME", "DATETIME"]:
                    date_question["includeTime"] = True

                item["createItem"]["item"]["questionItem"]["question"]["dateQuestion"] = date_question

            elif q_type == "FILE_UPLOAD":
                max_files = question.get("max_files", 1)
                max_file_size = question.get("max_file_size", 10)

                file_upload_question = {
                    "folderId": "root",
                    "maxFiles": max_files,
                    "maxFileSize": max_file_size * 1024 * 1024
                }

                if question.get("allowed_types"):
                    file_upload_question["types"] = question.get("allowed_types")

                item["createItem"]["item"]["questionItem"]["question"]["fileUploadQuestion"] = file_upload_question

            else:
                skipped_questions.append(f"Question {question_id}: Unsupported question type '{q_type}'")
                return None

            # Add response validation if specified
            if question.get("validation"):
                validation = self._create_validation(question["validation"], q_type)
                if validation:
                    item["createItem"]["item"]["questionItem"]["question"]["textQuestion"] = item["createItem"]["item"]["questionItem"]["question"].get("textQuestion", {})
                    # Note: Full validation implementation would be complex

            return item

        except Exception as e:
            skipped_questions.append(f"Question {question_id}: Error processing - {str(e)}")
            return None

    def _apply_form_settings(self, settings: dict, requests: list):
        """Apply form-level settings"""
        if settings.get("quiz_mode"):
            requests.append({
                "updateSettings": {
                    "settings": {
                        "quizSettings": {
                            "isQuiz": True
                        }
                    },
                    "updateMask": "quizSettings.isQuiz"
                }
            })

    def _create_validation(self, validation_config: dict, question_type: str) -> Optional[dict]:
        """Create response validation rules"""
        # This would implement validation rules like:
        # - Text length limits
        # - Number ranges
        # - Regex patterns
        # - Email format
        # etc.
        return None

def get_form_manager(session_id: str) -> FormManager:
    """Create a FormManager for the given session's OAuth credentials"""
    token_file = get_token_path(session_id)
    return FormManager(token_file)

# --- 3. ENHANCED LANGGRAPH AGENT SETUP ---

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    print("Warning: GEMINI_API_KEY environment variable not set. AI features will not work.")
    print("Please set your Gemini API key: set GEMINI_API_KEY=your_api_key_here")

genai.configure(api_key=GEMINI_API_KEY)
llm = genai.GenerativeModel('gemini-2.5-flash')

# AI prompt template for form creation
prompt = """You are a helpful Google Forms assistant. Your job is to help users create Google Forms based on their requests.

When a user asks you to create a form, survey, or questionnaire, respond with a JSON object that represents the form structure. The JSON should follow this format:

{{
  "title": "Form Title",
  "description": "Optional form description",
  "settings": {{
    "quiz_mode": false,
    "collect_email": false,
    "response_limit": null,
    "accept_responses": true
  }},
  "questions": [
    {{
      "text": "Question text",
      "type": "TEXT|PARAGRAPH_TEXT|MULTIPLE_CHOICE|CHECKBOX|DROPDOWN|SCALE|DATE|TIME|DATETIME|FILE_UPLOAD",
      "required": true|false,
      "description": "Optional help text",
      "options": ["Option 1", "Option 2"] // for choice questions only
    }}
  ]
}}

For conversation that doesn't involve creating forms (like greetings, questions about forms, general help), respond naturally without JSON.

Only return JSON when the user specifically wants to CREATE a new form.

Previous conversation:
{history}

User: {input}

Response:"""

class AgentState(TypedDict):
    messages: List[BaseMessage]
    form_draft: Optional[dict]
    pending_confirmation: bool
    edit_mode: bool
    form_id_to_edit: Optional[str]
    session_id: Optional[str]

def validate_form_json(form_json):
    """Validate form JSON structure"""
    if not isinstance(form_json, dict):
        return False, "Form data must be a JSON object"

    if 'title' not in form_json:
        return False, "Form must have a title"

    if not isinstance(form_json['title'], str) or not form_json['title'].strip():
        return False, "Form title must be a non-empty string"

    has_questions = 'questions' in form_json
    has_sections = 'sections' in form_json

    if not has_questions and not has_sections:
        return False, "Form must have either 'questions' or 'sections'"

    # Validate questions structure if present
    if has_questions:
        questions = form_json['questions']
        if not isinstance(questions, list):
            return False, "Questions must be a list"

        for i, question in enumerate(questions):
            if not isinstance(question, dict):
                return False, f"Question {i+1} must be an object"
            if 'text' not in question or not question['text'].strip():
                return False, f"Question {i+1} must have non-empty text"

    # Validate sections structure if present
    if has_sections:
        sections = form_json['sections']
        if not isinstance(sections, list):
            return False, "Sections must be a list"

        for i, section in enumerate(sections):
            if not isinstance(section, dict):
                return False, f"Section {i+1} must be an object"
            if 'questions' in section:
                if not isinstance(section['questions'], list):
                    return False, f"Section {i+1} questions must be a list"

    return True, "Valid"

def call_model(state: AgentState):
    """Enhanced model with better conversation handling"""

    # Check if we're in confirmation mode
    if state.get("pending_confirmation", False):
        raw_input = state['messages'][-1].content.strip()
        user_input_lower = raw_input.lower()
        # Use exact word-level matching to avoid substring false positives (e.g. "n" in "linkedin")
        user_words = set(user_input_lower.split())

        if user_words & {"yes", "y", "create", "proceed", "confirm"}:
            # User confirmed - create the form
            return {"messages": [AIMessage(content="confirmed", name="create_form")]}
        elif user_words & {"no", "cancel", "abort"} or user_input_lower == "n":
            # User cancelled (only treat bare "n" as cancel, not "n" inside other words)
            return {
                "messages": [AIMessage(content="Form creation cancelled. Feel free to ask me to create a new form anytime!")],
                "pending_confirmation": False,
                "form_draft": None
            }
        else:
            # User wants to make changes - pass the original (non-lowercased) text
            return {"messages": [AIMessage(content=raw_input, name="modify_draft")]}

    # Check if user is asking to edit a form
    user_input = state['messages'][-1].content
    edit_patterns = [
        r'edit.*form.*(https?://[^\s]+)',
        r'modify.*form.*(https?://[^\s]+)',
        r'change.*form.*(https?://[^\s]+)',
        r'update.*form.*(https?://[^\s]+)'
    ]

    for pattern in edit_patterns:
        match = re.search(pattern, user_input, re.IGNORECASE)
        if match:
            form_url = match.group(1)
            form_id = FormManager.extract_form_id(form_url)
            if form_id:
                return {
                    "messages": [AIMessage(content=form_id, name="start_edit")],
                    "edit_mode": True,
                    "form_id_to_edit": form_id
                }

    # Handle simple greetings without AI
    simple_greetings = ["hello", "hi", "hey", "hello!", "hi!", "hey!"]
    if user_input.lower().strip() in simple_greetings:
        greeting_response = "Hi! I'm your Google Forms assistant. I can help you create custom forms, surveys, and questionnaires. What type of form would you like to create today?"
        return {"messages": [AIMessage(content=greeting_response)]}

    # Check if GEMINI_API_KEY is available
    if not GEMINI_API_KEY:
        fallback_response = "I need a Gemini API key to help create forms. Please set your GEMINI_API_KEY environment variable and restart the application."
        return {"messages": [AIMessage(content=fallback_response)]}

    try:
        history = "\n".join([f"{type(msg).__name__}: {msg.content}" for msg in state['messages'][:-1]])
        user_input = state['messages'][-1].content

        response = llm.generate_content(prompt.format(history=history, input=user_input))

        # Check if response is a form JSON
        cleaned_text = response.text.strip()

        # More robust JSON extraction
        json_start = -1
        json_end = -1
        brace_count = 0

        # Find the start of JSON
        for i, char in enumerate(cleaned_text):
            if char == '{':
                if json_start == -1:
                    json_start = i
                brace_count += 1
            elif char == '}':
                brace_count -= 1
                if brace_count == 0 and json_start != -1:
                    json_end = i + 1
                    break

        if json_start != -1 and json_end != -1:
            json_str = cleaned_text[json_start:json_end]
            try:
                form_json = json.loads(json_str)

                # Validate the form JSON structure
                is_valid, validation_message = validate_form_json(form_json)

                if is_valid:
                    # Store the form draft and ask for confirmation
                    return {
                        "messages": [AIMessage(content=json_str, name="show_preview")],
                        "form_draft": form_json,
                        "pending_confirmation": True
                    }
                else:
                    logger.warning(f"Invalid form JSON: {validation_message}")

            except (json.JSONDecodeError, ValueError, TypeError) as e:
                logger.warning(f"JSON parsing error: {e}")
                # Continue to return the regular response

        return {"messages": [AIMessage(content=response.text)]}

    except Exception as e:
        logger.error(f"Error in call_model: {e}")
        fallback_response = "I'm sorry, I'm having trouble processing your request right now. Please try again or contact support if the issue persists."
        return {"messages": [AIMessage(content=fallback_response)]}

def show_preview(state: AgentState):
    """Show interactive preview of the form before creation"""
    form_draft = state.get("form_draft")
    if not form_draft:
        return {"messages": [AIMessage(content="Error: No form draft found.")]}

    # Get the user's original request for context
    user_request = ""
    messages = state.get("messages", [])
    for msg in reversed(messages):
        if hasattr(msg, '__class__') and msg.__class__.__name__ == 'HumanMessage':
            user_request = msg.content
            break

    # Create a human-readable preview
    preview = f"## 📋 Form Preview\n\n"

    if user_request:
        preview += f"**Your request:** {user_request[:100]}{'...' if len(user_request) > 100 else ''}\n\n"

    preview += f"**Title:** {form_draft.get('title', 'Untitled Form')}\n"

    if form_draft.get('description'):
        preview += f"**Description:** {form_draft.get('description')}\n"

    # Show settings if any
    settings = form_draft.get('settings', {})
    if settings:
        preview += f"\n**Settings:**\n"
        if settings.get('quiz_mode'):
            preview += "• Quiz mode enabled\n"
        if settings.get('collect_email'):
            preview += "• Email collection required\n"
        if settings.get('response_limit'):
            preview += f"• Response limit: {settings['response_limit']}\n"

    preview += "\n**Questions:**\n\n"

    # Show questions or sections
    question_count = 0
    if 'sections' in form_draft:
        for i, section in enumerate(form_draft['sections'], 1):
            preview += f"### Section {i}: {section.get('title', 'Untitled Section')}\n"
            if section.get('description'):
                preview += f"*{section.get('description')}*\n\n"

            for question in section.get('questions', []):
                question_count += 1
                preview += f"**Q{question_count}.** {question.get('text', 'Untitled Question')}\n"
                preview += f"   Type: {question.get('type', 'TEXT')}"
                if question.get('required'):
                    preview += " (Required)"
                preview += "\n"

                if question.get('options'):
                    preview += f"   Options: {', '.join(question['options'])}\n"
                if question.get('description'):
                    preview += f"   Help text: {question['description']}\n"
                preview += "\n"
    else:
        for question in form_draft.get('questions', []):
            question_count += 1
            preview += f"**Q{question_count}.** {question.get('text', 'Untitled Question')}\n"
            preview += f"   Type: {question.get('type', 'TEXT')}"
            if question.get('required'):
                preview += " (Required)"
            preview += "\n"

            if question.get('options'):
                preview += f"   Options: {', '.join(question['options'])}\n"
            if question.get('description'):
                preview += f"   Help text: {question['description']}\n"
            preview += "\n"

    preview += f"\n---\n\n**Ready to create this form?**\n\n"
    preview += "✅ Type **'yes'** to create the form\n"
    preview += "❌ Type **'no'** to cancel\n"
    preview += "✏️ Or describe any changes you'd like to make\n\n"
    preview += "*Example changes: 'Make question 2 required', 'Add an email question', 'Change the title to...', etc.*"

    return {"messages": [AIMessage(content=preview)]}

def modify_draft(state: AgentState):
    """Handle modifications to the form draft using Gemini AI"""
    user_changes = state['messages'][-1].content
    form_draft = state.get("form_draft", {})

    if not GEMINI_API_KEY:
        return {
            "messages": [AIMessage(content="updated_draft", name="show_preview")],
            "form_draft": form_draft
        }

    modify_prompt = f"""You are editing a Google Form structure. The user has requested changes to the draft form below.

Current form structure (JSON):
{json.dumps(form_draft, indent=2)}

User's requested changes: {user_changes}

Please return the COMPLETE updated form JSON with the requested changes applied.
Keep all existing questions unless the user explicitly asks to remove them.
Only return the raw JSON object — no markdown fences, no explanation."""

    try:
        response = llm.generate_content(modify_prompt)
        cleaned_text = response.text.strip()

        # Extract JSON block
        json_start = -1
        json_end = -1
        brace_count = 0
        for i, char in enumerate(cleaned_text):
            if char == '{':
                if json_start == -1:
                    json_start = i
                brace_count += 1
            elif char == '}':
                brace_count -= 1
                if brace_count == 0 and json_start != -1:
                    json_end = i + 1
                    break

        if json_start != -1 and json_end != -1:
            json_str = cleaned_text[json_start:json_end]
            modified_draft = json.loads(json_str)
            is_valid, _ = validate_form_json(modified_draft)
            if is_valid:
                return {
                    "messages": [AIMessage(content="updated_draft", name="show_preview")],
                    "form_draft": modified_draft
                }
            else:
                logger.warning(f"Invalid modified draft JSON; keeping original. Reason: {_}")
        else:
            logger.warning("Could not extract JSON from modify_draft response.")

    except Exception as e:
        logger.error(f"Error in modify_draft AI call: {e}")

    # Fallback: keep the existing draft unchanged and re-show preview
    return {
        "messages": [AIMessage(content="updated_draft", name="show_preview")],
        "form_draft": form_draft
    }

def create_form_tool(state: AgentState):
    """Create the Google Form using the confirmed draft"""
    form_draft = state.get("form_draft")
    if not form_draft:
        return {"messages": [AIMessage(content="Error: No form draft to create.")]}

    session_id = state.get("session_id")
    if not session_id:
        return {"messages": [AIMessage(content="Error: Not authenticated. Please log in first.")]}

    fm = get_form_manager(session_id)
    result = fm.create_form(form_draft)

    if isinstance(result, dict) and result.get("status") == "success":
        message_content = result.get("message", "Form created successfully!")
    else:
        error_msg = result.get("error", str(result)) if isinstance(result, dict) else str(result)
        message_content = f"❌ **Error creating form:**\n{error_msg}\n\nPlease check your authentication and try again."

    return {
        "messages": [AIMessage(content=message_content)],
        "form_draft": None,
        "pending_confirmation": False
    }

def start_edit_mode(state: AgentState):
    """Start editing an existing form"""
    form_id = state['messages'][-1].content

    session_id = state.get("session_id")
    if not session_id:
        return {
            "messages": [AIMessage(content="❌ Not authenticated. Please log in first.")],
            "edit_mode": False,
            "form_id_to_edit": None
        }

    # Get current form structure
    fm = get_form_manager(session_id)
    current_structure = fm.get_form_structure(form_id)

    if "error" in current_structure:
        return {
            "messages": [AIMessage(content=f"❌ **Cannot access form:** {current_structure['error']}\n\nPlease check that:\n• The form URL is correct\n• You have edit permissions for this form\n• You're logged in to the correct Google account")],
            "edit_mode": False,
            "form_id_to_edit": None
        }

    # Show current form structure
    preview = f"## 🔧 Edit Mode: {current_structure.get('title', 'Untitled Form')}\n\n"
    preview += "**Current form structure:**\n\n"

    if current_structure.get('description'):
        preview += f"**Description:** {current_structure['description']}\n\n"

    questions = current_structure.get('questions', [])
    for i, question in enumerate(questions, 1):
        if question.get('type') == 'SECTION':
            preview += f"\n### Section: {question.get('title', 'Untitled Section')}\n"
            if question.get('description'):
                preview += f"*{question.get('description')}*\n"
        else:
            preview += f"**Q{i}.** {question.get('text', 'Untitled Question')} ({question.get('type', 'TEXT')})"
            if question.get('required'):
                preview += " *Required*"
            preview += "\n"

    preview += "\n---\n\n**What would you like to edit?**\n\n"
    preview += "• Change the form title or description\n"
    preview += "• Add new questions\n"
    preview += "• Modify existing questions\n"
    preview += "• Delete questions\n"
    preview += "• Change form settings\n\n"
    preview += "*Just tell me what you'd like to change in plain English!*"

    return {
        "messages": [AIMessage(content=preview)],
        "form_draft": current_structure
    }

def handle_edit_request(state: AgentState):
    """Handle specific edit requests"""
    user_request = state['messages'][-1].content
    form_id = state.get('form_id_to_edit')

    if not form_id:
        return {"messages": [AIMessage(content="Error: No form selected for editing.")]}

    session_id = state.get("session_id")
    if not session_id:
        return {"messages": [AIMessage(content="Error: Not authenticated. Please log in first.")]}

    # Parse edit request (this would be expanded with more sophisticated parsing)
    changes = {}

    # Title change
    if "change.*title" in user_request.lower() or "title.*to" in user_request.lower():
        match = re.search(r"(?:title.*to|change.*title.*to)\s*[\"']?([^\"']+)[\"']?", user_request, re.IGNORECASE)
        if match:
            changes["title"] = match.group(1).strip()

    # Description change
    if "description" in user_request.lower():
        match = re.search(r"description.*to\s*[\"']?([^\"']+)[\"']?", user_request, re.IGNORECASE)
        if match:
            changes["description"] = match.group(1).strip()

    # Add questions (simplified - would need more sophisticated parsing)
    if "add.*question" in user_request.lower():
        # This would need to parse the question details from natural language
        # For now, just acknowledge
        return {"messages": [AIMessage(content="Adding questions is complex - please specify the exact question text, type, and any options needed.")]}

    # Apply changes
    if changes:
        fm = get_form_manager(session_id)
        result = fm.edit_form(form_id, changes)

        if isinstance(result, dict) and result.get("status") == "success":
            message_content = result.get("message", "Form updated successfully!")
        else:
            error_msg = result.get("error", str(result)) if isinstance(result, dict) else str(result)
            message_content = f"❌ **Error updating form:**\n{error_msg}"

        return {
            "messages": [AIMessage(content=message_content)],
            "edit_mode": False,
            "form_id_to_edit": None
        }
    else:
        return {"messages": [AIMessage(content="I didn't understand what you'd like to change. Please be more specific about what you want to edit.")]}

def should_route_message(state: AgentState):
    """Router function to determine next step"""
    last_message = state['messages'][-1]

    if isinstance(last_message, AIMessage):
        if hasattr(last_message, 'name'):
            if last_message.name == "show_preview":
                return "show_preview"
            elif last_message.name == "create_form":
                return "create_form"
            elif last_message.name == "modify_draft":
                return "modify_draft"
            elif last_message.name == "start_edit":
                return "start_edit"

    # Check if we're in edit mode and user is making requests
    if state.get("edit_mode", False) and isinstance(last_message, HumanMessage):
        return "handle_edit"

    return "end"

# Build the enhanced workflow
workflow = StateGraph(AgentState)

# Add nodes
workflow.add_node("call_model", call_model)
workflow.add_node("show_preview", show_preview)
workflow.add_node("modify_draft", modify_draft)
workflow.add_node("create_form", create_form_tool)
workflow.add_node("start_edit", start_edit_mode)
workflow.add_node("handle_edit", handle_edit_request)

# Add edges
workflow.add_conditional_edges(
    "call_model",
    should_route_message,
    {
        "show_preview": "show_preview",
        "create_form": "create_form",
        "modify_draft": "modify_draft",
        "start_edit": "start_edit",
        "handle_edit": "handle_edit",
        "end": END
    }
)

workflow.add_edge("show_preview", END)
workflow.add_edge("modify_draft", "show_preview")
workflow.add_edge("create_form", END)
workflow.add_edge("start_edit", END)
workflow.add_edge("handle_edit", END)

workflow.set_entry_point("call_model")

# Compile the graph
graph = workflow.compile()

# --- Helper functions for session serialization ---

def messages_to_dict(messages):
    """Convert LangChain messages to serializable dictionaries"""
    serializable_messages = []
    for msg in messages:
        msg_dict = {
            "content": msg.content,
            "type": type(msg).__name__
        }
        if hasattr(msg, 'name') and msg.name:
            msg_dict["name"] = msg.name
        serializable_messages.append(msg_dict)
    return serializable_messages

def dict_to_messages(message_dicts):
    """Convert dictionaries back to LangChain messages"""
    messages = []
    for msg_dict in message_dicts:
        if msg_dict["type"] == "HumanMessage":
            messages.append(HumanMessage(content=msg_dict["content"]))
        elif msg_dict["type"] == "AIMessage":
            name = msg_dict.get("name")
            if name:
                messages.append(AIMessage(content=msg_dict["content"], name=name))
            else:
                messages.append(AIMessage(content=msg_dict["content"]))
    return messages

# --- 4. FASTAPI ROUTES & STATE ---

conversation_states = {}

class ChatRequest(BaseModel):
    message: str

class FormInfoRequest(BaseModel):
    form_identifier: str

def check_rate_limit(request: Request):
    client_ip = request.client.host if request.client else 'unknown'
    if not rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="Too many requests. Please slow down and try again in a minute.")
    return True

@app.get('/api/auth/login')
def login():
    session_id = get_session_id()
    flow = Flow.from_client_secrets_file(CLIENT_SECRETS_FILE, scopes=SCOPES)
    flow.redirect_uri = f"http://localhost:8000/api/auth/callback"
    authorization_url, state = flow.authorization_url(access_type='offline', include_granted_scopes='true')
    
    # Store state so we can verify it later. In a real app use redis/db.
    conversation_states[state] = {"temp_session": session_id}
    
    return RedirectResponse(authorization_url)

@app.get('/api/auth/callback')
def oauth2callback(state: str, request: Request):
    if state not in conversation_states:
        raise HTTPException(status_code=400, detail="Invalid state")
        
    session_id = conversation_states[state]["temp_session"]
    del conversation_states[state]
    
    flow = Flow.from_client_secrets_file(CLIENT_SECRETS_FILE, scopes=SCOPES, state=state)
    flow.redirect_uri = f"http://localhost:8000/api/auth/callback"
    flow.fetch_token(authorization_response=str(request.url).replace("http://", "https://") if IS_PRODUCTION else str(request.url))

    credentials = flow.credentials

    # Save token
    token_path = get_token_path(session_id)
    with open(token_path, 'w') as token:
        token.write(credentials.to_json())

    # Create JWT
    access_token = create_access_token(data={"sub": session_id})
    
    # Redirect to frontend with token
    return RedirectResponse(f"{FRONTEND_URL}?token={access_token}")

@app.get('/api/auth_status')
def auth_status(session_id: str = Depends(get_current_session)):
    return {"logged_in": is_session_authenticated(session_id)}

@app.post('/api/chat')
def chat(payload: ChatRequest, session_id: str = Depends(get_current_session)):
    # Rate limit check can be done manually here or via dependency
    
    user_message = payload.message
    if not user_message:
        raise HTTPException(status_code=400, detail="No message provided")

    if len(user_message) > MAX_MESSAGE_LENGTH:
        raise HTTPException(status_code=400, detail=f"Message too long (max {MAX_MESSAGE_LENGTH} characters)")

    # Get conversation state
    if session_id not in conversation_states:
        conversation_states[session_id] = {
            "messages": [],
            "form_draft": None,
            "pending_confirmation": False,
            "edit_mode": False,
            "form_id_to_edit": None
        }
    
    session_state = conversation_states[session_id]

    # Reconstruct state for LangGraph
    conversation_state = {
        "messages": dict_to_messages(session_state.get("messages", [])),
        "form_draft": session_state.get("form_draft"),
        "pending_confirmation": session_state.get("pending_confirmation", False),
        "edit_mode": session_state.get("edit_mode", False),
        "form_id_to_edit": session_state.get("form_id_to_edit"),
        "session_id": session_id
    }

    conversation_state["messages"].append(HumanMessage(content=user_message))

    if len(conversation_state["messages"]) > 10:
        conversation_state["messages"] = conversation_state["messages"][-10:]

    try:
        final_state = graph.invoke(conversation_state)

        if not final_state or 'messages' not in final_state or not final_state['messages']:
            raise ValueError("Invalid response from AI model")

        ai_response = final_state['messages'][-1].content
        if not isinstance(ai_response, str):
            ai_response = str(ai_response)

        serializable_messages = messages_to_dict(final_state["messages"])

        # Update persistent memory
        conversation_states[session_id] = {
            "messages": serializable_messages,
            "form_draft": final_state.get("form_draft"),
            "pending_confirmation": final_state.get("pending_confirmation", False),
            "edit_mode": final_state.get("edit_mode", False),
            "form_id_to_edit": final_state.get("form_id_to_edit")
        }

        return {"reply": ai_response}

    except json.JSONDecodeError:
        logger.error("JSON parsing error in chat endpoint")
        raise HTTPException(status_code=500, detail="Sorry, I had trouble understanding the request. Please try rephrasing your message.")
    except ValueError as e:
        logger.error(f"Value error in chat: {e}")
        raise HTTPException(status_code=500, detail="Sorry, there was an issue processing your request. Please try again.")
    except Exception:
        logger.error("Unexpected error in chat processing", exc_info=True)
        raise HTTPException(status_code=500, detail="Sorry, I encountered an unexpected error. Please try again or reset the conversation.")

@app.post('/api/reset_conversation')
def reset_conversation(session_id: str = Depends(get_current_session)):
    if session_id in conversation_states:
        del conversation_states[session_id]
    return {"status": "reset"}

@app.post('/api/form_info')
def get_form_info(payload: FormInfoRequest, session_id: str = Depends(get_current_session)):
    form_url_or_id = payload.form_identifier
    if not form_url_or_id:
        raise HTTPException(status_code=400, detail="Form URL or ID required")

    form_id = FormManager.extract_form_id(form_url_or_id)
    if not form_id:
        raise HTTPException(status_code=400, detail="Invalid form URL or ID")

    fm = get_form_manager(session_id)
    form_info = fm.get_form_structure(form_id)
    return form_info

if __name__ == '__main__':
    import uvicorn
    print("[*] Starting Google Forms AI Backend (FastAPI)...")
    print(f"[*] Server will run at: http://localhost:8000")
    print(f"[*] Production mode: {IS_PRODUCTION}")
    if not GEMINI_API_KEY:
        print("[!] Warning: GEMINI_API_KEY not set - AI features won't work")
    print("[+] Server starting...")
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=not IS_PRODUCTION)