from pydantic import BaseModel


class ProjectCreate(BaseModel):
    __module__ = "server"

    name: str
    description: str | None = ""


class ProjectUpdate(BaseModel):
    __module__ = "server"

    name: str | None = None
    description: str | None = None


class FileCreate(BaseModel):
    project_id: str
    name: str
    content: str = ""
    file_type: str = ""
    path: str = ""
    parent_path: str = ""
    is_folder: bool = False


class FileUpdate(BaseModel):
    name: str | None = None
    content: str | None = None


class FolderCreate(BaseModel):
    project_id: str
    name: str
    parent_path: str = ""


class FileMove(BaseModel):
    new_parent_path: str
