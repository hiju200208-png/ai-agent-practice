import os
import secrets
import psycopg

from pathlib import Path
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Header
from pydantic import BaseModel, Field
from psycopg import sql


# 환경변수 로딩
load_dotenv(Path(__file__).resolve().parents[1] / ".env")


# CRUD Router 설정
router = APIRouter(
    prefix="/api/crud",
    tags=["CRUD"]
)


# 데이터 등록 요청 모델
class CrudBody(BaseModel):
    content: str = Field(min_length=1, max_length=1000)


# CRUD API 인증 확인
def check_authorization(authorization: str):

    if os.getenv("CRUD_ENABLED") != "1":
        raise HTTPException(403, "CRUD is disabled")

    token = os.getenv("CRUD_API_TOKEN", "")

    if not token or not secrets.compare_digest(
        authorization.encode("utf-8"),
        ("Bearer " + token).encode("utf-8")
    ):
        raise HTTPException(
            403,
            "Unauthorized CRUD request"
        )


# Supabase PostgreSQL 연결
def get_connection():

    if os.getenv("CRUD_ENABLED") != "1":
        raise HTTPException(403, "CRUD is disabled")

    conn = psycopg.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ["DB_PORT"]),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode=os.environ["DB_SSLMODE"],
        connect_timeout=10
    )

    try:
        with conn.cursor() as cur:

            cur.execute(
                "SELECT current_user, current_schema()"
            )

            db_user, db_schema = cur.fetchone()

            expected_user = os.environ["DB_USER"].split(".")[0]
            expected_schema = os.environ["DB_SCHEMA"]

            # 개인 DB 계정 확인
            if db_user != expected_user:
                raise HTTPException(
                    403, "DB account mismatch"
                )

            # 개인 Schema 확인
            if db_schema != expected_schema:
                raise HTTPException(
                    403, "DB schema mismatch"
                )

        return conn

    except Exception:
        conn.close()
        raise


# Health API: 실제 DB 연결 확인
@router.get("/health")
def crud_health(
    authorization: str = Header(default="")
):

    check_authorization(authorization)

    try:
        with get_connection() as conn:

            return {
                "status": "ok",
                "module": "crud",
                "database_connected": True
            }

    except HTTPException:
        raise

    except Exception:
        raise HTTPException(
            503,
            "Database connection failed"
        )


# CREATE API: 데이터 등록
@router.post("", status_code=201)
def create_item(
    body: CrudBody,
    authorization: str = Header(default="")
):

    # 인증 토큰 확인
    check_authorization(authorization)

    try:
        with get_connection() as conn:

            with conn.cursor() as cur:

                # 개인 Schema의 테스트 테이블 사용
                table = sql.Identifier(
                    os.environ["DB_SCHEMA"],
                    "crud_test"
                )

                # 데이터 등록
                cur.execute(
                    sql.SQL("""
                        INSERT INTO {} (content)
                        VALUES (%s)
                        RETURNING id, content, created_at
                    """).format(table),
                    (body.content,)
                )

                row = cur.fetchone()

            # 변경사항 저장
            conn.commit()

            return {
                "status": "success",
                "operation": "CREATE",
                "id": row[0],
                "content": row[1],
                "created_at": row[2]
            }

    except HTTPException:
        raise

    except Exception:
        raise HTTPException(
            503,
            "Data creation failed"
        )
