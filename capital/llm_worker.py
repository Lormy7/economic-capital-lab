"""One lazy local LLM process. Requests and answers are JSON lines."""

import json
import sys


def main():
    try:
        from llama_cpp import Llama

        model = Llama(
            model_path=sys.argv[1],
            n_ctx=8192,
            n_threads=4,
            n_gpu_layers=0,
            offload_kqv=False,
            verbose=False,
        )
    except Exception as exc:
        print(
            json.dumps(
                {"error": "Локальная LLM недоступна: " + str(exc)}, ensure_ascii=False
            ),
            flush=True,
        )
        return
    for line in sys.stdin:
        try:
            request = json.loads(line)
            response = model.create_chat_completion(
                messages=request["messages"],
                temperature=0,
                max_tokens=350,
                response_format={"type": "json_object", "schema": request["schema"]},
            )
            text = response["choices"][0]["message"]["content"]
            print(
                json.dumps({"answer": json.loads(text)}, ensure_ascii=False), flush=True
            )
        except Exception as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
