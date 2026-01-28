from fastapi import FastAPI, APIRouter, HTTPException, Depends, status, UploadFile, File
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional
import uuid
from datetime import datetime, timedelta
import bcrypt
import jwt
from emergentintegrations.llm.chat import LlmChat, UserMessage
import base64

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# JWT configuration
SECRET_KEY = os.environ.get('JWT_SECRET_KEY', 'your-secret-key-change-in-production')
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_DAYS = 30

# Emergent LLM Key
EMERGENT_LLM_KEY = os.environ.get('EMERGENT_LLM_KEY', '')

# Create the main app
app = FastAPI()
api_router = APIRouter(prefix="/api")
security = HTTPBearer()

# ============= MODELS =============

class UserRegister(BaseModel):
    email: EmailStr
    password: str
    name: str
    phone: Optional[str] = None

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class UserResponse(BaseModel):
    id: str
    email: str
    name: str
    phone: Optional[str] = None
    avatar: Optional[str] = None
    rating: float = 0.0
    created_at: datetime

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse

class ListingCreate(BaseModel):
    title: str
    description: str
    category: str
    price: float
    condition: str  # new, like_new, used
    images: List[str]  # base64 encoded
    location: Optional[str] = None

class ListingResponse(BaseModel):
    id: str
    title: str
    description: str
    category: str
    price: float
    condition: str
    images: List[str]
    location: Optional[str] = None
    seller_id: str
    seller_name: str
    seller_avatar: Optional[str] = None
    status: str = "active"
    created_at: datetime

class MessageCreate(BaseModel):
    receiver_id: str
    listing_id: str
    text: str

class MessageResponse(BaseModel):
    id: str
    sender_id: str
    sender_name: str
    sender_avatar: Optional[str] = None
    receiver_id: str
    listing_id: str
    text: str
    read: bool = False
    created_at: datetime

class ConversationResponse(BaseModel):
    user_id: str
    user_name: str
    user_avatar: Optional[str] = None
    listing_id: str
    listing_title: str
    listing_image: Optional[str] = None
    last_message: str
    last_message_time: datetime
    unread_count: int = 0

class AIDescriptionRequest(BaseModel):
    title: str
    category: str
    condition: str

class ProfileUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    avatar: Optional[str] = None

# ============= AUTH HELPERS =============

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))

def create_access_token(user_id: str) -> str:
    expire = datetime.utcnow() + timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS)
    to_encode = {"sub": user_id, "exp": expire}
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    try:
        payload = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = payload.get("sub")
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = await db.users.find_one({"_id": user_id})
        if user is None:
            raise HTTPException(status_code=401, detail="User not found")
        return user
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

# ============= AUTH ENDPOINTS =============

@api_router.post("/auth/register", response_model=TokenResponse)
async def register(user_data: UserRegister):
    # Check if user exists
    existing_user = await db.users.find_one({"email": user_data.email})
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")
    
    # Create user
    user_id = str(uuid.uuid4())
    user = {
        "_id": user_id,
        "email": user_data.email,
        "password_hash": hash_password(user_data.password),
        "name": user_data.name,
        "phone": user_data.phone,
        "avatar": None,
        "rating": 0.0,
        "created_at": datetime.utcnow()
    }
    await db.users.insert_one(user)
    
    # Create token
    token = create_access_token(user_id)
    
    user_response = UserResponse(
        id=user_id,
        email=user["email"],
        name=user["name"],
        phone=user["phone"],
        avatar=user["avatar"],
        rating=user["rating"],
        created_at=user["created_at"]
    )
    
    return TokenResponse(access_token=token, user=user_response)

@api_router.post("/auth/login", response_model=TokenResponse)
async def login(credentials: UserLogin):
    user = await db.users.find_one({"email": credentials.email})
    if not user or not verify_password(credentials.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    
    token = create_access_token(user["_id"])
    
    user_response = UserResponse(
        id=user["_id"],
        email=user["email"],
        name=user["name"],
        phone=user.get("phone"),
        avatar=user.get("avatar"),
        rating=user.get("rating", 0.0),
        created_at=user["created_at"]
    )
    
    return TokenResponse(access_token=token, user=user_response)

@api_router.get("/auth/me", response_model=UserResponse)
async def get_me(current_user = Depends(get_current_user)):
    return UserResponse(
        id=current_user["_id"],
        email=current_user["email"],
        name=current_user["name"],
        phone=current_user.get("phone"),
        avatar=current_user.get("avatar"),
        rating=current_user.get("rating", 0.0),
        created_at=current_user["created_at"]
    )

# ============= USER ENDPOINTS =============

@api_router.put("/users/profile", response_model=UserResponse)
async def update_profile(profile_data: ProfileUpdate, current_user = Depends(get_current_user)):
    update_data = {k: v for k, v in profile_data.dict().items() if v is not None}
    
    if update_data:
        await db.users.update_one(
            {"_id": current_user["_id"]},
            {"$set": update_data}
        )
    
    updated_user = await db.users.find_one({"_id": current_user["_id"]})
    return UserResponse(
        id=updated_user["_id"],
        email=updated_user["email"],
        name=updated_user["name"],
        phone=updated_user.get("phone"),
        avatar=updated_user.get("avatar"),
        rating=updated_user.get("rating", 0.0),
        created_at=updated_user["created_at"]
    )

@api_router.get("/users/{user_id}", response_model=UserResponse)
async def get_user(user_id: str):
    user = await db.users.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    return UserResponse(
        id=user["_id"],
        email=user["email"],
        name=user["name"],
        phone=user.get("phone"),
        avatar=user.get("avatar"),
        rating=user.get("rating", 0.0),
        created_at=user["created_at"]
    )

# ============= LISTING ENDPOINTS =============

@api_router.post("/listings", response_model=ListingResponse)
async def create_listing(listing_data: ListingCreate, current_user = Depends(get_current_user)):
    listing_id = str(uuid.uuid4())
    listing = {
        "_id": listing_id,
        "title": listing_data.title,
        "description": listing_data.description,
        "category": listing_data.category,
        "price": listing_data.price,
        "condition": listing_data.condition,
        "images": listing_data.images,
        "location": listing_data.location,
        "seller_id": current_user["_id"],
        "status": "active",
        "created_at": datetime.utcnow()
    }
    await db.listings.insert_one(listing)
    
    return ListingResponse(
        id=listing_id,
        title=listing["title"],
        description=listing["description"],
        category=listing["category"],
        price=listing["price"],
        condition=listing["condition"],
        images=listing["images"],
        location=listing["location"],
        seller_id=current_user["_id"],
        seller_name=current_user["name"],
        seller_avatar=current_user.get("avatar"),
        status=listing["status"],
        created_at=listing["created_at"]
    )

@api_router.get("/listings", response_model=List[ListingResponse])
async def get_listings(
    category: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    condition: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    skip: int = 0
):
    query = {"status": "active"}
    
    if category:
        query["category"] = category
    if min_price is not None:
        query["price"] = query.get("price", {})
        query["price"]["$gte"] = min_price
    if max_price is not None:
        query["price"] = query.get("price", {})
        query["price"]["$lte"] = max_price
    if condition:
        query["condition"] = condition
    if search:
        query["$or"] = [
            {"title": {"$regex": search, "$options": "i"}},
            {"description": {"$regex": search, "$options": "i"}}
        ]
    
    listings = await db.listings.find(query).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    result = []
    for listing in listings:
        seller = await db.users.find_one({"_id": listing["seller_id"]})
        result.append(ListingResponse(
            id=listing["_id"],
            title=listing["title"],
            description=listing["description"],
            category=listing["category"],
            price=listing["price"],
            condition=listing["condition"],
            images=listing["images"],
            location=listing.get("location"),
            seller_id=listing["seller_id"],
            seller_name=seller["name"] if seller else "Unknown",
            seller_avatar=seller.get("avatar") if seller else None,
            status=listing["status"],
            created_at=listing["created_at"]
        ))
    
    return result

@api_router.get("/listings/{listing_id}", response_model=ListingResponse)
async def get_listing(listing_id: str):
    listing = await db.listings.find_one({"_id": listing_id})
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    
    seller = await db.users.find_one({"_id": listing["seller_id"]})
    return ListingResponse(
        id=listing["_id"],
        title=listing["title"],
        description=listing["description"],
        category=listing["category"],
        price=listing["price"],
        condition=listing["condition"],
        images=listing["images"],
        location=listing.get("location"),
        seller_id=listing["seller_id"],
        seller_name=seller["name"] if seller else "Unknown",
        seller_avatar=seller.get("avatar") if seller else None,
        status=listing["status"],
        created_at=listing["created_at"]
    )

@api_router.get("/listings/my/all", response_model=List[ListingResponse])
async def get_my_listings(current_user = Depends(get_current_user)):
    listings = await db.listings.find({"seller_id": current_user["_id"]}).sort("created_at", -1).to_list(100)
    
    result = []
    for listing in listings:
        result.append(ListingResponse(
            id=listing["_id"],
            title=listing["title"],
            description=listing["description"],
            category=listing["category"],
            price=listing["price"],
            condition=listing["condition"],
            images=listing["images"],
            location=listing.get("location"),
            seller_id=listing["seller_id"],
            seller_name=current_user["name"],
            seller_avatar=current_user.get("avatar"),
            status=listing["status"],
            created_at=listing["created_at"]
        ))
    
    return result

@api_router.delete("/listings/{listing_id}")
async def delete_listing(listing_id: str, current_user = Depends(get_current_user)):
    listing = await db.listings.find_one({"_id": listing_id})
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    
    if listing["seller_id"] != current_user["_id"]:
        raise HTTPException(status_code=403, detail="Not authorized")
    
    await db.listings.delete_one({"_id": listing_id})
    return {"message": "Listing deleted successfully"}

# ============= MESSAGE ENDPOINTS =============

@api_router.post("/messages", response_model=MessageResponse)
async def send_message(message_data: MessageCreate, current_user = Depends(get_current_user)):
    message_id = str(uuid.uuid4())
    message = {
        "_id": message_id,
        "sender_id": current_user["_id"],
        "receiver_id": message_data.receiver_id,
        "listing_id": message_data.listing_id,
        "text": message_data.text,
        "read": False,
        "created_at": datetime.utcnow()
    }
    await db.messages.insert_one(message)
    
    return MessageResponse(
        id=message_id,
        sender_id=current_user["_id"],
        sender_name=current_user["name"],
        sender_avatar=current_user.get("avatar"),
        receiver_id=message_data.receiver_id,
        listing_id=message_data.listing_id,
        text=message_data.text,
        read=False,
        created_at=message["created_at"]
    )

@api_router.get("/messages/conversations", response_model=List[ConversationResponse])
async def get_conversations(current_user = Depends(get_current_user)):
    # Get all messages where user is sender or receiver
    messages = await db.messages.find({
        "$or": [
            {"sender_id": current_user["_id"]},
            {"receiver_id": current_user["_id"]}
        ]
    }).sort("created_at", -1).to_list(1000)
    
    # Group by conversation (other user + listing)
    conversations = {}
    for msg in messages:
        other_user_id = msg["receiver_id"] if msg["sender_id"] == current_user["_id"] else msg["sender_id"]
        conv_key = f"{other_user_id}_{msg['listing_id']}"
        
        if conv_key not in conversations:
            conversations[conv_key] = {
                "user_id": other_user_id,
                "listing_id": msg["listing_id"],
                "last_message": msg["text"],
                "last_message_time": msg["created_at"],
                "unread_count": 0
            }
        
        if msg["receiver_id"] == current_user["_id"] and not msg["read"]:
            conversations[conv_key]["unread_count"] += 1
    
    # Enrich with user and listing data
    result = []
    for conv in conversations.values():
        user = await db.users.find_one({"_id": conv["user_id"]})
        listing = await db.listings.find_one({"_id": conv["listing_id"]})
        
        if user and listing:
            result.append(ConversationResponse(
                user_id=conv["user_id"],
                user_name=user["name"],
                user_avatar=user.get("avatar"),
                listing_id=conv["listing_id"],
                listing_title=listing["title"],
                listing_image=listing["images"][0] if listing["images"] else None,
                last_message=conv["last_message"],
                last_message_time=conv["last_message_time"],
                unread_count=conv["unread_count"]
            ))
    
    return sorted(result, key=lambda x: x.last_message_time, reverse=True)

@api_router.get("/messages/{listing_id}/{other_user_id}", response_model=List[MessageResponse])
async def get_messages(listing_id: str, other_user_id: str, current_user = Depends(get_current_user)):
    messages = await db.messages.find({
        "listing_id": listing_id,
        "$or": [
            {"sender_id": current_user["_id"], "receiver_id": other_user_id},
            {"sender_id": other_user_id, "receiver_id": current_user["_id"]}
        ]
    }).sort("created_at", 1).to_list(1000)
    
    # Mark messages as read
    await db.messages.update_many(
        {
            "receiver_id": current_user["_id"],
            "sender_id": other_user_id,
            "listing_id": listing_id,
            "read": False
        },
        {"$set": {"read": True}}
    )
    
    result = []
    for msg in messages:
        sender = await db.users.find_one({"_id": msg["sender_id"]})
        result.append(MessageResponse(
            id=msg["_id"],
            sender_id=msg["sender_id"],
            sender_name=sender["name"] if sender else "Unknown",
            sender_avatar=sender.get("avatar") if sender else None,
            receiver_id=msg["receiver_id"],
            listing_id=msg["listing_id"],
            text=msg["text"],
            read=msg["read"],
            created_at=msg["created_at"]
        ))
    
    return result

# ============= AI ENDPOINTS =============

@api_router.post("/ai/generate-description")
async def generate_description(request: AIDescriptionRequest, current_user = Depends(get_current_user)):
    try:
        # Initialize AI chat
        chat = LlmChat(
            api_key=EMERGENT_LLM_KEY,
            session_id=f"description_{current_user['_id']}",
            system_message="Ти - помічник для створення привабливих описів товарів для українського маркетплейсу. Створюй короткі, інформативні та привабливі описи українською мовою."
        )
        chat.with_model("gemini", "gemini-3-flash-preview")
        
        # Create prompt
        condition_map = {
            "new": "новий",
            "like_new": "як новий",
            "used": "вживаний"
        }
        condition_ua = condition_map.get(request.condition, request.condition)
        
        prompt = f"""Створи привабливий опис товару для маркетплейсу:

Назва: {request.title}
Категорія: {request.category}
Стан: {condition_ua}

Опис має бути:
- 2-3 речення
- Інформативним та привабливим
- Українською мовою
- Без зайвих деталей
- Підкреслювати переваги товару

Тільки опис товару, без додаткового тексту:"""
        
        user_message = UserMessage(text=prompt)
        response = await chat.send_message(user_message)
        
        return {"description": response.strip()}
    except Exception as e:
        logging.error(f"AI generation error: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to generate description: {str(e)}")

# ============= CATEGORIES =============

@api_router.get("/categories")
async def get_categories():
    return [
        {"id": "electronics", "name": "Електроніка", "icon": "laptop"},
        {"id": "fashion", "name": "Мода", "icon": "shirt"},
        {"id": "home", "name": "Дім і сад", "icon": "home"},
        {"id": "sports", "name": "Спорт", "icon": "basketball"},
        {"id": "kids", "name": "Дитячі товари", "icon": "baby-carriage"},
        {"id": "auto", "name": "Авто", "icon": "car"},
        {"id": "books", "name": "Книги", "icon": "book"},
        {"id": "other", "name": "Інше", "icon": "ellipsis-h"}
    ]

# Include router
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
