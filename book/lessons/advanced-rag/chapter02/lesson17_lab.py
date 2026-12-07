"""Lesson 17 offline runnable lab. Synthetic data; no API or DB calls."""
import argparse
import asyncio
import json
from typing import Iterator, Literal
from langchain_core.messages import AIMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from langchain_core.runnables import RunnableLambda, RunnableGenerator
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

PROMPT = ChatPromptTemplate.from_messages([
    ("system", "교육용 합성 자료만 사용. 근거 부족 시 보류."),
    ("human", "{question}"),
])
QUESTIONS = ["안전대 실제 수량", "안전대 필요 수량", "날씨"]

def direct(question):
    if question == QUESTIONS[0]:
        return "8개"
    if question == QUESTIONS[1]:
        return "10개"
    return "근거 부족으로 보류"

def mock_model(value):
    return AIMessage(content=direct(value.to_messages()[-1].content))

MODEL = RunnableLambda(mock_model)
CHAIN = PROMPT | MODEL | StrOutputParser()

class Answer(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    answer: str
    sources: list[str]
    abstained: bool

    @model_validator(mode="after")
    def consistency(self):
        if self.abstained == bool(self.sources):
            raise ValueError("sources required for answer, forbidden for abstention")
        return self

def structured(question):
    answer = CHAIN.invoke({"question": question})
    ids = {QUESTIONS[0]: ["FALL-01"], QUESTIONS[1]: ["FALL-02"]}
    payload = {"answer": answer, "sources": ids.get(question, []),
               "abstained": question not in ids}
    return Answer.model_validate_json(json.dumps(payload))

def pieces(inputs: Iterator[str]) -> Iterator[str]:
    for value in inputs:
        yield from value.split(" ") if " " in value else list(value)

STREAM = CHAIN | RunnableGenerator(pieces)

async def async_run():
    return await asyncio.gather(*(CHAIN.ainvoke({"question": q}) for q in QUESTIONS))

def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["messages","prompt","invoke","stages","compare","structured","invalid","adapter","batch","async","stream"])
    p.add_argument("--question", default=QUESTIONS[0])
    args = p.parse_args()
    q = args.question
    data = {"question": q}
    if args.action in ("messages","prompt"):
        for m in PROMPT.invoke(data).to_messages():
            print(m.type, m.content)
    elif args.action == "invoke":
        print(CHAIN.invoke(data))
    elif args.action == "stages":
        a = PROMPT.invoke(data)
        b = MODEL.invoke(a)
        c = StrOutputParser().invoke(b)
        for x in (data,a,b,c):
            print(type(x).__name__, x)
    elif args.action == "compare":
        print([(direct(x), CHAIN.invoke({"question": x})) for x in QUESTIONS])
    elif args.action == "structured":
        print(structured(q).model_dump_json())
    elif args.action == "invalid":
        try:
            Answer.model_validate({"answer":"8개","abstained":"false"})
        except ValidationError:
            print("VALIDATION_REJECTED")
        else:
            raise RuntimeError("invalid payload accepted")
    elif args.action == "adapter":
        second = RunnableLambda(lambda v: AIMessage(content=direct(v.to_messages()[-1].content)))
        for m in (MODEL,second):
            print((PROMPT | m | StrOutputParser()).invoke(data))
    elif args.action == "batch":
        print(CHAIN.batch([{"question": x} for x in QUESTIONS], config={"max_concurrency":2}))
    elif args.action == "async":
        print(asyncio.run(async_run()))
    elif args.action == "stream":
        for part in STREAM.stream(data):
            print(repr(part))
    print("mode=FIXTURE model_api_calls=0")

if __name__ == "__main__":
    main()
