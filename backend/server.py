from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from openai import OpenAI
import os
import numpy as np
from functools import lru_cache

client = OpenAI()

AGENT_MEMORY = []
PENDING_REQUESTS = {}


def call_gpt(file, question, code, startLine, endLine):
    repo_root = os.path.dirname(file)

    print("=== RETRIEVAL DEBUG ===")
    print("Repo root:", repo_root)

    context_chunks = retrieve_context_semantic(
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

CRITICAL RULES (MUST FOLLOW EXACTLY):
- The replacement field REPLACES the selected lines entirely.
- The original code in the selected range will be REMOVED.
- DO NOT include any original lines unless they are intentionally modified.
- DO NOT duplicate existing code.
- If no change is required for a line, OMIT it entirely.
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

@lru_cache(maxsize=1)
def build_index(repo_root):
    chunks = []

    files = walk_repo(repo_root, extensions=[".py", ".ts", ".js"])
    for path in files:
        text = read_file(path)
        for chunk in chunk_text(text):
            chunks.append((path, chunk))

    embeddings = client.embeddings.create(
        model="text-embedding-3-large",
        input=[chunk for _, chunk in chunks]
    )

    vectors = [np.array(e.embedding) for e in embeddings.data]
    return chunks, vectors

def cosine(a, b):
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))

def retrieve_context_semantic(repo_root, query, k=5):
    chunks, vectors = build_index(repo_root)

    query_vec = np.array(
        client.embeddings.create(
            model="text-embedding-3-large",
            input=query
        ).data[0].embedding
    )

    scored = [
        (cosine(query_vec, vec), path, chunk)
        for (path, chunk), vec in zip(chunks, vectors)
    ]

    scored.sort(reverse=True)
    return scored[:k]

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == "/feedback":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            data = json.loads(body.decode("utf-8"))

            request_id = data["request_id"]
            applied = data["applied"]

            if request_id not in PENDING_REQUESTS:
                self.send_response(400)
                self.end_headers()
                return

            entry = PENDING_REQUESTS.pop(request_id)

            AGENT_MEMORY.append({
                "file": entry["file"],
                "question": entry["question"],
                "edits": entry["edits"],
                "applied": applied
            })

            print("MEMORY UPDATED:", AGENT_MEMORY[-1])
            print("MEMORY SIZE:", len(AGENT_MEMORY))

            self.send_response(200)
            self.end_headers()
            return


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

        request_id = str(len(PENDING_REQUESTS) + 1)

        PENDING_REQUESTS[request_id] = {
            "file": data["file"],
            "question": data["question"],
            "edits": gpt_response["edits"]
        }

        response = {
            **gpt_response,
            "request_id": request_id
        }


        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response, indent=2).encode("utf-8"))

def main():
    print("Backend running on http://localhost:8000")
    HTTPServer(("localhost", 8000), Handler).serve_forever()

if __name__ == "__main__":
    main()
