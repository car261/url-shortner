import os
import redis
import psycopg2
from flask import Flask, request, redirect, jsonify
import string
from functools import wraps


app = Flask(__name__)

ALPHABET = string.digits + string.ascii_lowercase + string.ascii_uppercase



cache = redis.Redis(
    host=os.environ.get("REDIS_HOST", "redis"),
    port=int(os.environ.get("REDIS_PORT", 6379)),
    decode_responses=True,
)
def rate_limit(max_requests=10,window=60):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args,**kwargs):
            client_ip = request.remote_addr
            key = f"rate_limit:{client_ip}"
            current  = cache.get(key)
            if current and int(current)>=max_requests:
                return jsonify({"error": "Rate limit exceeded. Try again later."}), 429

            pipe = cache.pipeline()
            pipe.incr(key)
            pipe.expire(key,window)
            pipe.execute()
            return f(*args, **kwargs)
        return decorated_function
    return decorator



def get_db():
    return psycopg2.connect(
        host=os.environ.get("POSTGRES_HOST", "db"),
        dbname=os.environ.get("POSTGRES_DB", "urlshortener"),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "postgres"),
    )

def base62_encode(num):
    """Convert a database ID into a short alphanumeric string."""
    if num == 0:
        return ALPHABET[0]
    result = []
    while num > 0:
        num, remainder = divmod(num, 62)
        result.append(ALPHABET[remainder])
    return "".join(reversed(result))


def base62_decode(code):
    """Convert a short code back into the original database ID."""
    num = 0
    for char in code:
        num = num * 62 + ALPHABET.index(char)
    return num

@app.route("/shorten", methods=["POST"])
@rate_limit(max_requests=10,window=60)
def shorten_url():
    # Grab the long URL from the request body
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "Missing url field"}), 400

    long_url = data["url"]

    # Save to PostgreSQL - the database assigns an auto-incrementing ID
    conn = get_db()
    cur = conn.cursor()
    cur.execute("INSERT INTO urls (long_url) VALUES (%s) RETURNING id", (long_url,))
    url_id = cur.fetchone()[0]
    conn.commit()
    cur.close()
    conn.close()

    # Encode the database ID into a short code
    short_code = base62_encode(url_id)

    # Cache the mapping for fast redirects later
    cache.set(short_code, long_url)

    return jsonify({"short_url": f"http://localhost:5000/{short_code}", "short_code": short_code}), 201

@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200

@app.route("/<short_code>")
def redirect_url(short_code):
    try:
        url_id = base62_decode(short_code)
    except ValueError:
        return jsonify({"error": "Invalid short URL"}), 404

    long_url = cache.get(short_code)

    if long_url:
        return redirect(long_url, code=302)

    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT long_url FROM urls WHERE id = %s",
                (url_id,),
            )
            result = cur.fetchone()

    if not result:
        return jsonify({"error": "Short URL not found"}), 404

    long_url = result[0]
    cache.set(short_code, long_url, ex=86400)

    return redirect(long_url, code=302)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)