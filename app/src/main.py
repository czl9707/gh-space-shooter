"""FastAPI web app for gh-space-shooter GIF generation."""

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.requests import Request
from fastapi.responses import HTMLResponse, Response
# from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from gh_space_shooter.animation_pipeline import encode_animation
from gh_space_shooter.game import ColumnStrategy, RandomStrategy, RowStrategy, BaseStrategy
from gh_space_shooter.github_client import GitHubAPIError, GitHubClient
from gh_space_shooter.output import (
    media_type_for_output_format,
    output_path_for_format,
    supported_output_formats,
)

load_dotenv()

app = FastAPI(title="GitHub Space Shooter")

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
# app.mount("/public", StaticFiles(directory=Path(__file__).parent / "public"), name="public")


STRATEGY_MAP: dict[str, type[BaseStrategy]] = {
    "column": ColumnStrategy,
    "row": RowStrategy,
    "random": RandomStrategy,
}


def generate_animation(
    username: str, strategy: str, output_format: str, token: str
) -> bytes:
    """Generate a space shooter animation for a GitHub user."""
    with GitHubClient(token) as client:
        data = client.get_contribution_graph(username)

    strategy_class: type[BaseStrategy] = STRATEGY_MAP.get(strategy, RandomStrategy)
    strat = strategy_class()

    return encode_animation(
        data=data,
        strategy=strat,
        output_path=output_path_for_format(output_format),
        fps=25,
        watermark=True,
        max_frames=250,
    )

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Serve the main page."""
    return templates.TemplateResponse(request, "index.html")


@app.get("/api/generate")
async def generate(
    username: str = Query(..., min_length=1, description="GitHub username"),
    strategy: str = Query("random", description="Animation strategy"),
    output_format: str = Query("gif", alias="format", description="Output format"),
):
    """Generate and return a space shooter animation."""
    token = os.getenv("GH_TOKEN")
    if not token:
        raise HTTPException(status_code=500, detail="GitHub token not configured")

    if strategy not in STRATEGY_MAP:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid strategy. Choose from: {', '.join(STRATEGY_MAP.keys())}",
        )

    output_format = output_format.lower()
    if output_format not in supported_output_formats():
        raise HTTPException(
            status_code=400,
            detail=f"Invalid format. Choose from: {', '.join(supported_output_formats())}",
        )

    try:
        encoded = generate_animation(username, strategy, output_format, token)
        extension = output_path_for_format(output_format).rsplit(".", 1)[-1]
        return Response(
            content=encoded,
            media_type=media_type_for_output_format(output_format),
            headers={
                "Response-Type": "blob",
                "Content-Disposition": f"inline; filename={username}-space-shooter.{extension}"
            },
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except GitHubAPIError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate animation: {e}")
