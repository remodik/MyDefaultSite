import base64
import os
import uuid
from typing import Any

from core.database import ensure_db_connection
from core.security import get_current_admin
from core.serialization import utc_iso_string as _to_iso
from core.time import utc_now
from database import File as FileModel
from database import Project, get_session
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from projects.schemas import (
    FileCreate,
    FileMove,
    FileUpdate,
    FolderCreate,
    ProjectCreate,
    ProjectUpdate,
)
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


def _infer_file_type(name: str, fallback: str = "txt") -> str:
    base_name = name.rsplit("/", 1)[-1].strip()
    if not base_name:
        return fallback

    if base_name.startswith(".") and base_name.count(".") == 1:
        ext = base_name[1:]
    else:
        _, ext = os.path.splitext(base_name)
        ext = ext[1:] if ext.startswith(".") else ext

    return ext.lower() if ext else fallback


def project_to_dict(project: Project) -> dict[str, Any]:
    return {
        "id": project.id,
        "name": project.name,
        "description": project.description or "",
        "created_by": project.created_by,
        "created_at": _to_iso(project.created_at),
    }


def file_to_dict(file: FileModel) -> dict[str, Any]:
    return {
        "id": file.id,
        "project_id": file.project_id,
        "name": file.name,
        "content": file.content,
        "path": file.path,
        "parent_path": file.parent_path,
        "is_folder": file.is_folder,
        "file_type": file.file_type,
        "is_binary": file.is_binary,
        "created_at": _to_iso(file.created_at),
        "updated_at": _to_iso(file.updated_at),
    }


@router.get(path="/api/projects")
async def get_projects(
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)

    result = await session.execute(select(Project))
    projects = [project_to_dict(project) for project in result.scalars().all()]
    return projects


@router.get(path="/api/projects/{project_id}")
async def get_project(
        project_id: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    project = await session.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    result = await session.execute(select(FileModel).where(FileModel.project_id == project_id))
    files = [file_to_dict(file) for file in result.scalars().all()]

    project_data = project_to_dict(project)
    project_data["files"] = files
    return project_data


@router.post(path="/api/projects")
async def create_project(
        project: ProjectCreate,
        current_user: dict[str, Any] = Depends(get_current_admin),
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    project_id = str(uuid.uuid4())
    project_obj = Project(
        id=project_id,
        name=project.name,
        description=project.description,
        created_by=current_user["id"],
        created_at=utc_now(),
    )
    session.add(project_obj)
    await session.commit()

    return project_to_dict(project_obj)


@router.put(path="/api/projects/{project_id}", dependencies=[Depends(get_current_admin)],)
async def update_project(
        project_id: str,
        project: ProjectUpdate,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    project_obj = await session.get(Project, project_id)
    if not project_obj:
        raise HTTPException(status_code=404, detail="Project not found")
    update_data = {k: v for k, v in project.dict().items() if v is not None}
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")

    for key, value in update_data.items():
        setattr(project_obj, key, value)

    await session.commit()
    await session.refresh(project_obj)

    return project_to_dict(project_obj)


@router.delete(path="/api/projects/{project_id}", dependencies=[Depends(get_current_admin)],)
async def delete_project(
        project_id: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)

    project_obj = await session.get(Project, project_id)
    if not project_obj:
        raise HTTPException(status_code=404, detail="Project not found")

    await session.execute(delete(FileModel).where(FileModel.project_id == project_id))
    await session.delete(project_obj)
    await session.commit()

    return {"message": "Project deleted"}


@router.post(path="/api/files", dependencies=[Depends(get_current_admin)],)
async def create_file(
        file: FileCreate,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    project_obj = await session.get(Project, file.project_id)
    if not project_obj:
        raise HTTPException(status_code=404, detail="Project not found")

    if file.parent_path:
        full_path = f"{file.parent_path}/{file.name}"
    else:
        full_path = file.name

    file_type = (file.file_type or "").strip().lower()
    if file.is_folder:
        file_type = "folder"
    if not file_type:
        file_type = _infer_file_type(file.name)

    file_id = str(uuid.uuid4())
    file_obj = FileModel(
        id=file_id,
        project_id=file.project_id,
        name=file.name,
        path=full_path,
        parent_path=file.parent_path,
        is_folder=file.is_folder,
        content=file.content,
        file_type=file_type,
        is_binary=False,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    session.add(file_obj)
    await session.commit()

    return file_to_dict(file_obj)


@router.post(path="/api/files/upload", dependencies=[Depends(get_current_admin)],)
async def upload_file(
        project_id: str = Form(...),
        file: UploadFile = File(...),
        parent_path: str = Form(""),
        encoding: str = Form(""),
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    content = await file.read()
    if encoding == "base64":
        try:
            content = base64.b64decode(content)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid base64 content")
    file_type = _infer_file_type(file.filename)

    if file_type in [
        "png",
        "jpg",
        "jpeg",
        "gif",
        "webp",
        "mp4",
        "avi",
        "mov",
        "webm",
        "ico",
    ]:
        content_str = base64.b64encode(content).decode("utf-8")
        is_binary = True
    else:
        try:
            content_str = content.decode("utf-8")
            is_binary = False
        except UnicodeDecodeError:
            content_str = base64.b64encode(content).decode("utf-8")
            is_binary = True

    file_id = str(uuid.uuid4())
    now = utc_now()
    clean_name = file.filename.rsplit('/', 1)[-1]
    full_path = f"{parent_path}/{clean_name}" if parent_path else clean_name

    file_obj = FileModel(
        id=file_id,
        project_id=project_id,
        name=clean_name,
        path=full_path,
        parent_path=parent_path,
        content=content_str,
        file_type=file_type,
        is_binary=is_binary,
        created_at=now,
        updated_at=now,
    )
    session.add(file_obj)
    await session.commit()

    return file_to_dict(file_obj)


@router.get(path="/api/files/{file_id}", dependencies=[Depends(get_current_admin)],)
async def get_file(
        file_id: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    file_obj = await session.get(FileModel, file_id)
    if not file_obj:
        raise HTTPException(status_code=404, detail="File not found")
    return file_to_dict(file_obj)


@router.put(path="/api/files/{file_id}", dependencies=[Depends(get_current_admin)],)
async def update_file(
        file_id: str,
        file: FileUpdate,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    file_obj = await session.get(FileModel, file_id)
    if not file_obj:
        raise HTTPException(status_code=404, detail="File not found")

    update_data = {k: v for k, v in file.dict().items() if v is not None}
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")

    for key, value in update_data.items():
        setattr(file_obj, key, value)
    file_obj.updated_at = utc_now()

    await session.commit()
    await session.refresh(file_obj)

    return file_to_dict(file_obj)


@router.delete(path="/api/files/{file_id}", dependencies=[Depends(get_current_admin)],)
async def delete_file(
        file_id: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)

    file_obj = await session.get(FileModel, file_id)
    if not file_obj:
        raise HTTPException(status_code=404, detail="File not found")

    if file_obj.is_folder:
        result = await session.execute(
            select(FileModel).where(
                FileModel.project_id == file_obj.project_id,
                FileModel.path.startswith(file_obj.path + "/")
            )
        )
        children = result.scalars().all()
        for child in children:
            await session.delete(child)

    await session.delete(file_obj)
    await session.commit()

    return {"message": "File deleted"}


@router.post(path="/api/folders", dependencies=[Depends(get_current_admin)],)
async def create_folder(
        folder: FolderCreate,
        session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    await ensure_db_connection(session)

    project_obj = await session.get(Project, folder.project_id)
    if not project_obj:
        raise HTTPException(status_code=404, detail="Project not found")

    if folder.parent_path:
        full_path = f"{folder.parent_path}/{folder.name}"
    else:
        full_path = folder.name

    folder_id = str(uuid.uuid4())
    folder_obj = FileModel(
        id=folder_id,
        project_id=folder.project_id,
        name=folder.name,
        path=full_path,
        parent_path=folder.parent_path,
        is_folder=True,
        content="",
        file_type="folder",
        is_binary=False,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    session.add(folder_obj)
    await session.commit()

    return file_to_dict(folder_obj)


@router.put(path="/api/files/{file_id}/move", dependencies=[Depends(get_current_admin)],)
async def move_file(
        file_id: str,
        move_data: FileMove,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    file_obj = await session.get(FileModel, file_id)

    if not file_obj:
        raise HTTPException(status_code=404, detail="File not found")
    old_path = file_obj.path
    new_parent_path = move_data.new_parent_path

    if new_parent_path:
        new_path = f"{new_parent_path}/{file_obj.name}"
    else:
        new_path = file_obj.name

    file_obj.parent_path = new_parent_path
    file_obj.path = new_path
    file_obj.updated_at = utc_now()

    if file_obj.is_folder:
        result = await session.execute(
            select(FileModel).where(
                FileModel.project_id == file_obj.project_id,
                FileModel.parent_path.startswith(old_path)
            )
        )
        children = result.scalars().all()

        for child in children:
            child.parent_path = child.parent_path.replace(old_path, new_path, 1)
            child.path = child.path.replace(old_path, new_path, 1)
            child.updated_at = utc_now()
    await session.commit()
    await session.refresh(file_obj)

    return file_to_dict(file_obj)


@router.put(path="/api/files/{file_id}/rename", dependencies=[Depends(get_current_admin)],)
async def rename_file(
        file_id: str,
        new_name: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    file_obj = await session.get(FileModel, file_id)
    if not file_obj:
        raise HTTPException(status_code=404, detail="File not found")
    old_path = file_obj.path

    if file_obj.parent_path:
        new_path = f"{file_obj.parent_path}/{new_name}"
    else:
        new_path = new_name

    file_obj.name = new_name
    file_obj.path = new_path
    file_obj.updated_at = utc_now()

    if file_obj.is_folder:
        result = await session.execute(
            select(FileModel).where(
                FileModel.project_id == file_obj.project_id,
                FileModel.parent_path.startswith(old_path)
            )
        )
        children = result.scalars().all()
        for child in children:
            child.parent_path = child.parent_path.replace(old_path, new_path, 1)
            child.path = child.path.replace(old_path, new_path, 1)
            child.updated_at = utc_now()
    await session.commit()
    await session.refresh(file_obj)

    return file_to_dict(file_obj)
