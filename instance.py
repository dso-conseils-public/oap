import uvicorn

from instance.main import app

def init():
    uvicorn.run(app, host="0.0.0.0", port=3000, log_level="info")

if __name__ == "__main__":
    init()
