from flask import Flask, request, jsonify
import time
app = Flask(__name__)
@app.route("/api/ingest", methods=["POST"])
def ingest():
    data = request.json
    print("received", data)
    return jsonify({"status": "ok", "ts": time.time()})
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
