from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.config import settings
from app.models import Base

def make_engine(url:str):
    if url.startswith("sqlite"):
        return create_engine(url,connect_args={"check_same_thread":False})
    return create_engine(url,pool_pre_ping=True)




engine = make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False)

def init_db():
    Base.metadata.create_all(bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()