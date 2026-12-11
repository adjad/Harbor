"""Mail accounts Harbor reads and sends from itself, on computers without a mail app to ask.

service/gmail_source.py stays the one door the rest of Harbor uses. On Linux its functions
pass an account that isn't Google's to reader.py here.
"""
