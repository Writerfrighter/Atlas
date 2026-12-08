
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from rulebot import run_bot

app = FastAPI(
    title="BIOBUZZ FTC Rulebot API",
    description="API for asking questions about FTC rules.",
    version="1.0.0"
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
