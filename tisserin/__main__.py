import os


def main() -> None:
    import uvicorn
    uvicorn.run("tisserin.app:app", host=os.environ.get("TISSERIN_HOST") or "127.0.0.1", port=int(os.environ.get("TISSERIN_PORT") or 7474),
                access_log=False)  # an address may hold a token


if __name__ == "__main__":
    main()
