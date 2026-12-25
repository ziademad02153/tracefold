"""HTTP adapter for running a project's finished firmware on a virtual board."""
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from execution_core.contracts import ProviderError
from providers import cpp_board
from providers.cpp_projects import read_projects
from providers.cpp_repository import walk


class BoardRun(BaseModel):
    repo: str = Field(max_length=300)
    image: str = Field(max_length=500)
    chip: str = Field(max_length=60, pattern=r'^[A-Za-z0-9_-]+$')
    seconds: int = Field(default=4, ge=1, le=30)


def create_board_router(connected, local_folder_of):
    router = APIRouter(prefix='/api/board')

    def folder_of(repo):
        connected(repo)
        folder = local_folder_of(repo) if repo.startswith('local/') else None
        if not folder or not Path(folder).is_dir():
            raise HTTPException(422, 'The virtual board needs a project folder on this computer, because it runs the finished .elf file built there.')
        return Path(folder).resolve()

    @router.get('')
    def images(repo: str):
        folder = folder_of(repo)
        found = cpp_board.images(folder)
        projects = read_projects(folder, walk(folder)) if found else []
        return {'images': [{'path': i, 'chip': cpp_board.chip_of(folder, i, projects)} for i in found]}

    @router.post('')
    def run(request: BoardRun):
        folder = folder_of(request.repo)
        if request.image not in cpp_board.images(folder):
            raise HTTPException(422, 'Choose one of the firmware files found in this project folder.')
        try:
            return cpp_board.run(folder / request.image, request.chip, request.seconds)
        except ProviderError as failure:
            raise HTTPException(422, str(failure)) from failure

    return router
