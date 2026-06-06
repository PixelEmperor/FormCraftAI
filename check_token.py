
import os
import socket
# Force IPv4 for Google API connections
def force_ipv4():
    try:
        old_getaddrinfo = socket.getaddrinfo
        def new_getaddrinfo(*args, **kwargs):
            responses = old_getaddrinfo(*args, **kwargs)
            return [response for response in responses if response[0] == socket.AF_INET]
        socket.getaddrinfo = new_getaddrinfo
        print("Forced IPv4 usage")
    except Exception as e:
        print(f"Failed to force IPv4: {e}")

force_ipv4()

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request as GoogleRequest
from googleapiclient.discovery import build

TOKEN_FILE = 'token.json'
SCOPES = ["https://www.googleapis.com/auth/forms.body", "https://www.googleapis.com/auth/drive.file"]

def check_token():
    if not os.path.exists(TOKEN_FILE):
        print("token.json not found")
        return

    try:
        credentials = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        if not credentials:
            print("Credentials loaded but are empty/None")
        elif not credentials.valid:
            print("Credentials are invalid")
            if credentials.expired and credentials.refresh_token:
                print("Credentials expired, attempting refresh...")
                try:
                    credentials.refresh(GoogleRequest())
                    print("Refresh successful")
                except Exception as e:
                    print(f"Refresh failed: {e}")
            else:
                print("Credentials invalid and cannot be refreshed")
        else:
            print("Credentials are valid")
            
        if credentials and credentials.valid:
             service = build('forms', 'v1', credentials=credentials)
             print("Service build successful")
             # Try to create a dummy form to test connectivity
             try:
                print("Attempting to create a dummy form...")
                form_body = {"info": {"title": "Test Form"}}
                new_form = service.forms().create(body=form_body).execute()
                print(f"Form created successfully: {new_form['formId']}")
                # Clean up if successful? No, let's keep it simple for now and maybe delete it later or let user manage it.
             except Exception as e:
                print(f"Form creation failed: {e}")
                
    except Exception as e:
        print(f"Error loading credentials: {e}")

if __name__ == "__main__":
    check_token()
