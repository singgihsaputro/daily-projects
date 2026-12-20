# gunicorn.conf.py for the kopiloka web app
bind = "0.0.0.0:8000"
workers = 2
timeout = 30
max_requests = 1000
accesslog = "-"
