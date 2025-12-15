from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from openai import OpenAI
import os

client = OpenAI()

def call_gpt(file, question, code, startLine, endLine):
    repo_root = os.path.dirname(file)

    print("=== RETRIEVAL DEBUG ===")
    print("Repo root:", repo_root)

    context_chunks = retrieve_context(
        repo_root=repo_root,
        query=question,
        k=5
    )

    print("Retrieved chunks:", len(context_chunks))
    for score, path, _ in context_chunks:
        print(" ", score, path)
    print("=======================")

    context_text = "\n\n".join(
        f"FILE: {path}\n{chunk}"
        for _, path, chunk in context_chunks
    )

    response = client.chat.completions.create(
        model="gpt-5.2",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"""
                Relevant repository context (READ ONLY):
                {context_text}

                Selected file: {file}
                Selected lines: {startLine}–{endLine}

                User question:
                {question}

                Selected code:
                {code}
                """
            }
        ],
        temperature=0,
        response_format={"type": "json_object"}
    )

    return response.choices[0].message.content



SYSTEM_PROMPT = """
You are Repo Agent.

You MUST respond with valid JSON only.
NO markdown.
NO explanations outside JSON.

Schema:
{
  "explanation": string,
  "edits": [
    {
      "file": string,
      "startLine": number,
      "endLine": number,
      "replacement": string
    }
  ]
}

Rules:
- replacement must be the FULL final text for the range
- do NOT repeat original code unless intentionally unchanged
- line numbers are inclusive
"""

def validate_response(resp):
    if "explanation" not in resp:
        raise ValueError("Missing explanation")
    if "edits" not in resp or not isinstance(resp["edits"], list):
        raise ValueError("Missing edits")

    for e in resp["edits"]:
        for key in ("file", "startLine", "endLine", "replacement"):
            if key not in e:
                raise ValueError(f"Missing key: {key}")

def walk_repo(root, extensions=None):
    files = []
    for dirpath, _, filenames in os.walk(root):
        for f in filenames:
            if extensions and not f.endswith(tuple(extensions)):
                continue
            files.append(os.path.join(dirpath, f))
    return files

def read_file(path, max_bytes=50_000):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(max_bytes)
    except Exception:
        return ""

def chunk_text(text, chunk_size=800, overlap=100):
    chunks = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        chunks.append(text[start:end])
        start += chunk_size - overlap
    return chunks

def keyword_score(chunk, query):
    score = 0
    for word in query.lower().split():
        score += chunk.lower().count(word)
    return score

def retrieve_context(repo_root, query, k=5):
    files = walk_repo(repo_root, extensions=[".py", ".ts", ".js"])
    scored = []

    for path in files:
        text = read_file(path)
        for chunk in chunk_text(text):
            score = keyword_score(chunk, query)
            if score > 0:
                scored.append((score, path, chunk))

    scored.sort(reverse=True)
    return scored[:k]

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/ask":
            self.send_response(404)
            self.end_headers()
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

        data = json.loads(body.decode("utf-8"))

        raw = call_gpt(
            file=data["file"],
            question=data["question"],
            code=data["code"],
            startLine=data["startLine"],
            endLine=data["endLine"]
        )
        
        print("RAW GPT OUTPUT:")
        print(raw)

        try:
            gpt_response = json.loads(raw.strip())
        except Exception as e:
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({
                "error": "GPT returned invalid JSON",
                "raw": raw
            }, indent=2).encode("utf-8"))
            return

        try:
            validate_response(gpt_response)
        except Exception as e:
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({
                "error": str(e),
                "raw": gpt_response
            }, indent=2).encode("utf-8"))
            return

        response = gpt_response

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response, indent=2).encode("utf-8"))

def main():
    print("Backend running on http://localhost:8000")
    HTTPServer(("localhost", 8000), Handler).serve_forever()

if __name__ == "__main__":
    main()
