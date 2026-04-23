from passlib.context import CryptContext
from datetime import datetime, timedelta
from typing import Optional
from jose import JWTError, jwt
import os
from dotenv import load_dotenv

load_dotenv()

# Secret key for JWT encoding/decoding. 
# In production, this should be a long random string stored in env vars.
SECRET_KEY = os.getenv("SECRET_KEY", "09d25e094faa6ca2556c818166b7a9563b93f7099f6f0f4caa6cf63b88e8d3e7")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 60 * 24 * 30)) # 30 days

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=15)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from . import database, schemas, crud, models

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")

async def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(database.get_db)):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            raise credentials_exception
        token_data = schemas.TokenData(mobile=username)
    except JWTError:
        raise credentials_exception
    
    # Try finding user by mobile (legacy/default)
    user = crud.get_user_by_mobile(db, mobile=username)
    
    # If not found, try by email
    if user is None:
        user = crud.get_user_by_email(db, email=username)
        
    if user is None:
        raise credentials_exception

    # Auto-downgrade if expired (2-hour grace period for timezone safety)
    if user.is_vip > 0 and user.subscription_end_date:
        if datetime.utcnow() > (user.subscription_end_date + timedelta(hours=2)):
            print(f"System Check: User {user.id} expired. Auto-downgrading.")
            user.is_vip = 0
            db.commit()
            
    # CHECK BAN STATUS
    if user.is_banned:
         raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Account banned: {user.ban_reason or 'No reason provided'}"
        )

    # Daily activity tracking: update last_login_at periodically
    # This ensures DAU/retention stats work even with long-lived JWT tokens
    # Also enables "online now" detection (updated every 5 min)
    try:
        now_utc = datetime.utcnow()
        needs_update = (user.last_login_at is None or 
                        (now_utc - user.last_login_at) > timedelta(minutes=5))
        
        if needs_update:
            # Check if we need a new daily login log entry (UTC date boundary)
            current_utc_date = now_utc.date()
            last_utc_date = None
            if user.last_login_at:
                last_utc_date = user.last_login_at.date()
            
            user.last_login_at = now_utc
            
            # Only create a login log entry once per day (for DAU/retention tracking)
            if last_utc_date != current_utc_date:
                log_entry = models.UserLoginLog(
                    user_id=user.id,
                    ip_address="session",
                    user_agent="daily-active"
                )
                db.add(log_entry)
            
            db.commit()
    except Exception:
        pass  # Never block auth on activity tracking failure

    return user

from jose import jwt, JWTError
def verify_token_access(token: str):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except JWTError:
        return None


from fastapi.security import OAuth2PasswordBearer
oauth2_scheme_optional = OAuth2PasswordBearer(tokenUrl="token", auto_error=False)

async def get_current_user_optional(token: str = Depends(oauth2_scheme_optional), db: Session = Depends(database.get_db)):
    """Return user if logged in, None otherwise (no error)"""
    if not token:
        return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            return None
        user = crud.get_user_by_mobile(db, mobile=username)
        if not user:
            user = crud.get_user_by_email(db, email=username)
        if user and user.is_vip > 0 and user.subscription_end_date:
            if datetime.utcnow() > (user.subscription_end_date + timedelta(hours=2)):
                user.is_vip = 0
                db.commit()
        return user
    except JWTError:
        return None
