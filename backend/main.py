
from fastapi import FastAPI

app = FastAPI(
    title="TaskForce AI Voice Agent API",
    description="Backend API for the multilingual AI receptionist",
    version="0.1.0"
)


@app.get("/")
async def root():
    return {
        "message": "TaskForce AI Voice Agent API is running"
    }


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "service": "taskforce-ai-backend"
    }
