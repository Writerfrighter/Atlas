
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from rulebot import run_bot

app = FastAPI(
    title="BIOBUZZ FTC Rulebot API",
    description="API for asking questions about FTC rules.",
    version="1.0.0"
)
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://atlas-b1d1c.web.app",
        "https://atlas-b1d1c.firebaseapp.com",
        "http://localhost:5173",
    ],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class Question(BaseModel):
    query: str


class Answer(BaseModel):
    answer: str


@app.get("/")
def home():
    return {"status": "BIOBUZZ API is running"}


@app.post("/ask", response_model=Answer)
def ask_question(question: Question):
    if not question.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Question cannot be empty."
        )

    try:
        answer = run_bot(question.query)
        return Answer(answer=answer)

    except Exception as error:
        print(f"Error processing question: {error}")
        raise HTTPException(
            status_code=500,
            detail="The rulebot encountered an error."
        )
