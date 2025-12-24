import os
import aiosqlite
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.requests import Request

# ================== PATHS ==================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "data", "contest.db")

# ================== APP ==================

app = FastAPI(title="Minecraft Contest")

app.mount(
    "/static",
    StaticFiles(directory=os.path.join(BASE_DIR, "static")),
    name="static"
)

templates = Jinja2Templates(
    directory=os.path.join(BASE_DIR, "templates")
)

# ================== ROUTES ==================

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {"request": request}
    )

@app.get("/api/teams")
async def get_teams():
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        query = """
        SELECT
            t.id,
            t.title,
            t.creator_id,
            t.x,
            t.y,
            t.z,
            GROUP_CONCAT(u.display_name, ', ') AS members,
            COUNT(u.tg_id) AS members_count
        FROM teams t
        LEFT JOIN users u ON u.team_id = t.id
        GROUP BY t.id
        ORDER BY t.id
        """
        cur = await db.execute(query)
        rows = await cur.fetchall()
        await cur.close()


    return [
        {
            "id": r[0],
            "title": r[1],
            "creator_id": r[2],
            "coords": (
                f"{r[3]} {r[4]} {r[5]}"
                if r[3] is not None else None
            ),
            "members": r[6] or "",
            "count": r[7],
        }
        for r in rows
    ]


# ================== LOCAL RUN ==================

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "web:app",
        host="127.0.0.1",
        port=8000,
        reload=False
    )
