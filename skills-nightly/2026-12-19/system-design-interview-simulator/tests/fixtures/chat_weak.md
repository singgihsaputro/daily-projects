Chat design (candidate: Rina Kusuma)

We use Kafka and Cassandra and Redis. Load balancer in front of chat servers.
Clients connect with WebSocket to chat servers.

Estimates:
50M DAU × 40 messages = 2B messages per day
2B / 86400 = 23 messages/s
storage per day: 2B × 100 bytes = 200 TB
storage per year = 200 TB x 365 = 73 PB
online at peak = 20% of 50M = 10M
servers = 10M / 100K = 1000 servers

Messages go to Kafka then to Cassandra. Redis holds online users.
Group messages are sent to every member.
API: POST /messages
