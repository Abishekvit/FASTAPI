from datetime import datetime
from pydantic import BaseModel, ConfigDict, EmailStr
from pydantic.types import conint
from typing import Literal
#to allow 0 or 1 only
class UserResponse(BaseModel):
    id : int
    email: EmailStr
    created_at: datetime
    class Config:
            from_attributes = True
class UserLogin(BaseModel):
     email: EmailStr
     password: str

# Creating schemas for request response

class Post(BaseModel):
    title: str
    content: str
    published: bool = True

class PostResponse(Post):
    id: int
    owner_id : int
    owner : UserResponse
    # created_at: datetime
    class Config:
        from_attributes = True
        #this class is to tell pydantic that orm dict can also be validated reponse
class PostVoteOut(BaseModel):
    Post: PostResponse
    votes : int
    class Config:
            from_attributes = True



class PostCreate(Post):
    pass

class UserCreate(BaseModel):
    email: EmailStr
    password: str
#pydantic model can validate password

class Token(BaseModel):
    access_token: str
    token_type: str

class TokenData(BaseModel):
     id: int | None = None

class GPTRequest(BaseModel):
    message: str
class CodeNote(BaseModel):
    line_number: int 
    significance: str 
    name: str
    advantage: str
class CodeNoteResponse(BaseModel):
    significance: str 
    name: str


#VOTE
class Vote(BaseModel):
    post_id: int
    dir : Literal[0,1]


#VECTOR
class ProjectCreate(BaseModel):
    name: str
    tech_stack: str
    description: str

class ProjectOut(BaseModel):
    id: int
    name: str
    tech_stack: str
    description: str
    created_at: datetime
    class Config:
        from_attributes = True

class VectorizeOut(BaseModel):
    embedded: int

class ProjectSearch(BaseModel):
    query: str
    limit: int = 5

class ChunkOut(BaseModel):
    id: int
    document_id: int
    page: int | None
    content: str
    model_config = ConfigDict(from_attributes=True)

class DocumentUploadOut(BaseModel):
    document_id: int
    chunks: list[ChunkOut]
    model_config = ConfigDict(from_attributes=True)

class RAGResponse(BaseModel):
    answer : str
    chunks: list[ChunkOut]
<<<<<<< HEAD
    model_config = ConfigDict(from_attributes=True)


=======
    model_config = ConfigDict(from_attributes=True)
>>>>>>> origin/main
