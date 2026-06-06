# FormCraft AI — AI-Powered Google Forms Builder

FormCraft AI is a sophisticated, full-stack application that utilizes artificial intelligence to design, draft, and create Google Forms directly from natural language descriptions. Combining the power of **FastAPI**, **React with Vite**, **LangGraph**, and **Google Gemini**, FormCraft AI provides an intuitive conversational interface where users can describe their needs in plain English and watch their customized Google Forms come to life.

---

## 🚀 Key Features

* **Natural Language Form Generation**: Describe your form (e.g., *"Create an event registration form with dietary preferences and t-shirt sizes"*), and the AI will design it for you.
* **Interactive Live Previews**: A structured, markdown-rendered interactive preview lets you review the form's fields, types, and options before it's actually built.
* **Refine Drafts Iteratively**: Tell the AI to tweak the draft form (e.g., *"Make question 3 required"*, *"Add a checkbox question for session interest"*) until it's exactly what you want.
* **Seamless Google Forms API Integration**: One-click generation creates the form in your personal Google Drive, providing edit and share links instantly.
* **Robust OAuth 2.0 & JWT Authentication**: Secure sign-in flow via Google Accounts. Authenticates your session and safely handles temporary OAuth tokens inside a sandboxed directory.
* **Edit Existing Forms**: Provide the URL or ID of an existing form, and use natural language commands to update the title, description, or questions.
* **Comprehensive Logging & Analytics**: A modular SQLite database logs user actions, API calls, and forms created, laying the groundwork for a rich analytics dashboard.

---

## 🛠️ Tech Stack

### Backend
* **FastAPI**: Modern, high-performance web framework for Python.
* **LangGraph & LangChain**: Manages the multi-step state machine workflow of the AI agent (analyzing request ➔ creating draft ➔ modifying draft ➔ confirmation ➔ final compilation).
* **Google Gemini AI**: Utilizes state-of-the-art Generative Models (`gemini-2.5-flash` or similar) to understand requirements and format structured JSON form drafts.
* **Google API Client Libraries**: Authenticates and performs direct read/write operations against the Google Forms and Google Drive APIs.
* **SQLite (with WAL mode)**: High-speed local database for user session management, form logs, and API audits.
* **PyJWT (python-jose)**: Creates and signs secure JWT tokens for modern API authentication.

### Frontend
* **React**: For a highly responsive, single-page application.
* **Vite**: Lightweight, lightning-fast development build tool.
* **Modern CSS**: Custom responsive styling featuring dynamic animations, floating layouts, and premium glassmorphism accents.
* **DOMPurify & Marked**: Securely compiles and sanitizes the markdown AI previews for safe interactive rendering in the web interface.

---

## 📂 Project Directory Structure

```
AI Agent Google Form/
├── frontend/               # React + Vite frontend application
│   ├── src/                # React source files (App.jsx, App.css, main.jsx, etc.)
│   ├── public/             # Static public assets
│   ├── package.json        # Frontend node packages
│   └── vite.config.js      # Vite configuration
├── tokens/                 # Sandboxed storage for active Google OAuth credentials
├── check_token.py          # Utility script to test token validity and connectivity
├── credentials.json        # Google Cloud OAuth 2.0 credentials (User Provided)
├── database.py             # SQLite interface for analytics and logging
├── main.py                 # Core FastAPI backend server & LangGraph AI state machine
├── requirements.txt        # Python backend dependencies
└── .env                    # Application environment configuration (User Provided)
```

---

## ⚙️ Prerequisites & Setup

### 1. Google Cloud Console Configuration
To communicate with Google APIs, you must create a Google Cloud Project and obtain OAuth credentials:
1. Go to the [Google Cloud Console](https://console.cloud.google.com/).
2. Create a new project.
3. Enable the **Google Forms API** and **Google Drive API** in the API Library.
4. Set up your **OAuth consent screen** (Internal or External testing mode). Add scopes:
   * `https://www.googleapis.com/auth/forms.body` (to read/write form structures)
   * `https://www.googleapis.com/auth/drive.file` (to authorize creating forms in Drive)
5. Under **Credentials**, create an **OAuth 2.0 Client ID** as a *Web Application*:
   * Add **Authorized Javascript Origins**: `http://localhost:8000` and `http://localhost:5173`
   * Add **Authorized Redirect URIs**: `http://localhost:8000/api/auth/callback`
6. Download the JSON credentials file, rename it to `credentials.json`, and place it in the root directory of this project.

### 2. Environment Configuration
Create a `.env` file in the project root with the following variables:
```ini
GEMINI_API_KEY=your_gemini_api_key_here
FLASK_SECRET_KEY=any_long_cryptographically_secure_random_string
FLASK_ENV=development
```
*(Note: A local database file `formcraft.db` will be initialized in the root directory automatically.)*

---

## 🏁 Getting Started

To run the application locally, you will need to start both the FastAPI backend and the Vite-React frontend.

### Running the Backend
1. Navigate to the project root directory.
2. Create and activate a Python virtual environment:
   ```bash
   # Windows
   python -m venv venv
   .\venv\Scripts\activate

   # macOS/Linux
   python3 -m venv venv
   source venv/bin/activate
   ```
3. Install the required Python libraries:
   ```bash
   pip install -r requirements.txt
   ```
4. Start the FastAPI server:
   ```bash
   python main.py
   ```
   The backend will start at `http://localhost:8000`.

### Running the Frontend
1. Open a new terminal and navigate to the `frontend/` directory:
   ```bash
   cd frontend
   ```
2. Install the Node package dependencies:
   ```bash
   npm install
   ```
3. Start the local Vite development server:
   ```bash
   npm run dev
   ```
   The frontend will start at `http://localhost:5173`. Open this URL in your web browser.

---

## 🤖 Under the Hood: The LangGraph Workflow

FormCraft AI uses **LangGraph** to model the AI assistant's state machine. This workflow handles complex user interaction patterns seamlessly:

```mermaid
graph TD
    A[User Input] --> B(call_model)
    B -->|Check State| C{Router}
    C -->|Draft Formed| D(show_preview)
    C -->|User Modification Request| E(modify_draft)
    C -->|Create Confirmed| F(create_form)
    C -->|Form URL Provided| G(start_edit)
    C -->|Edit Commands| H(handle_edit)
    C -->|Greeting/General Help| I[End Turn]
    
    D --> I
    E --> D
    F --> I
    G --> I
    H --> I
```

### State Machine Node Roles:
* **`call_model`**: Processes user request. If a new form is requested, generates structured JSON using Gemini.
* **`show_preview`**: Converts JSON drafts into a readable interactive preview, prompting the user for approval or adjustments.
* **`modify_draft`**: Re-invokes Gemini with the current draft JSON and user's requested revisions to generate a complete updated structure.
* **`create_form`**: Uses the validated credentials from the OAuth flow to call the Google Forms API, creating the form and returning the live links.
* **`start_edit`**: Uses Google Forms API to extract the questions and settings of an existing form to import it into "Edit Mode".
* **`handle_edit`**: Processes natural language instruction revisions to update title, description, or questions.

---

## 📝 License
This project is for educational and personal utility purposes. Please ensure compliance with Google API Terms of Service when deploying or using this tool.
