from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import List, Dict
from datetime import datetime
import json
from . import models, schemas, database, auth

router = APIRouter()

class ConnectionManager:
    def __init__(self):
        # Store active connections: sockets -> user_id
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        # Filter out closed connections
        to_remove = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                to_remove.append(connection)
        
        for conn in to_remove:
            self.disconnect(conn)

manager = ConnectionManager()

@router.get("/chat/history", response_model=List[schemas.ChatMessage])
def get_chat_history(limit: int = 50, db: Session = Depends(database.get_db)):
    msgs = db.query(models.ChatMessage).filter(models.ChatMessage.is_hidden == False).order_by(models.ChatMessage.created_at.desc()).limit(limit).all()
    # Enrich with user info manual mapping to avoid eager loading issues if any
    results = []
    for m in msgs:
        # Pydantic schema expects user_mobile, user_vip
        sender = m.user
        results.append({
            "id": m.id,
            "content": m.content,
            "user_id": m.user_id,
            "created_at": m.created_at,
            "user_mobile": sender.mobile if sender else "Unknown",
            "user_vip": sender.is_vip if sender else 0,
            "is_hidden": m.is_hidden
        })
    return results[::-1] # Return oldest first

@router.websocket("/ws/chat")
async def websocket_endpoint(websocket: WebSocket, token: str = Query(None), db: Session = Depends(database.get_db)):
    user = None
    if token:
        try:
            # Manually verify token since WebSocket doesn't support Header auth easily in JS
            payload = auth.verify_token_access(token)
            if payload:
                mobile = payload.get("sub")
                user = db.query(models.User).filter(models.User.mobile == mobile).first()
        except:
            pass
    
    await manager.connect(websocket)
    
    try:
        while True:
            data = await websocket.receive_text()
            # If user is not logged in, they can't send messages (enforced here)
            if not user:
                await websocket.send_json({"type": "error", "message": "Please login to send messages"})
                continue
                
            # Save to DB
            new_msg = models.ChatMessage(
                user_id=user.id,
                content=data
            )
            db.add(new_msg)
            db.commit()
            db.refresh(new_msg)
            
            # Broadcast
            msg_data = {
                "id": new_msg.id,
                "content": new_msg.content,
                "user_id": new_msg.user_id,
                "created_at": new_msg.created_at.isoformat(),
                "user_mobile": user.mobile,
                "user_vip": user.is_vip,
                "is_hidden": False
            }
            await manager.broadcast(msg_data)
            
    except WebSocketDisconnect:
        manager.disconnect(websocket)
