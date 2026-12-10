import os

MONGODB_URI = os.environ["MONGODB_URI"]
TMDB_API_KEY = os.environ.get("TMDB_API_KEY")
DISCORD_BOT_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
DATABASE_NAME = os.environ.get("DATABASE_NAME", "moviebot")
COLLECTION_NAME = os.environ.get("COLLECTION_NAME", "watchlist")
