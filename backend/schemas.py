from pydantic import BaseModel, validator, Field, EmailStr
from typing import Optional, List
from datetime import datetime
from enum import Enum

class UserBase(BaseModel):
    mobile: Optional[str] = None
    email: Optional[EmailStr] = None


class TaskOwner(BaseModel):
    """Public-facing owner info attached to community tasks."""
    id: int
    display_name: str = "User"
    avatar_url: Optional[str] = None
    is_vip: int = 0

    class Config:
        from_attributes = True

class UserCreate(UserBase):
    password: Optional[str] = None
    referral_code: Optional[str] = None 

class UserLogin(BaseModel):
    username: str # mobile or email
    password: str

class GoogleLogin(BaseModel):
    credential: str
    referral_code: Optional[str] = None

class EmailRegister(BaseModel):
    email: EmailStr
    code: str
    password: str
    username: Optional[str] = None
    referral_code: Optional[str] = None
    website: Optional[str] = None  # honeypot field

class VerificationCode(BaseModel):
    email: EmailStr

class ForgotPasswordRequest(BaseModel):
    email: EmailStr

class ResetPasswordRequest(BaseModel):
    email: EmailStr
    code: str
    new_password: str

class ChangePassword(BaseModel):
    current_password: Optional[str] = None
    new_password: str

class UpdateUsername(BaseModel):
    username: str

class User(UserBase):
    id: int
    is_vip: int # Changed to int
    balance: float
    commission_total: float
    usage_count: int
    
    google_id: Optional[str] = None
    is_email_verified: bool = False
    
    # Admin fields
    role: str = "user"
    is_banned: bool = False
    ban_reason: Optional[str] = None
    admin_notes: Optional[str] = None
    last_login_ip: Optional[str] = None
    last_login_at: Optional[datetime] = None
    avatar_url: Optional[str] = None
    referral_code: str # This user's own referral code
    
    paypal_subscription_id: Optional[str] = None
    subscription_end_date: Optional[datetime] = None
    subscription_plan_id: Optional[str] = None
    created_at: Optional[datetime] = None
    needs_setup: bool = False
    has_password: bool = False
    show_favorites_publicly: bool = False

    @validator('subscription_end_date', 'last_login_at', 'created_at')
    def enforce_utc_timezone(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

    class Config:
        from_attributes = True

class Token(BaseModel):
    access_token: str
    token_type: str

class TokenData(BaseModel):
    mobile: Optional[str] = None

class SetupProfile(BaseModel):
    username: str
    password: str

class TaskBase(BaseModel):
    type: str # IMAGE, VIDEO, VIDEO2VIDEO
    prompt: Optional[str] = Field(None, max_length=2000)

class TaskCreate(TaskBase):
    input_image_url: str
    first_frame_url: Optional[str] = None  # V2V first-frame image URL
    duration: Optional[int] = None  # V2V clip duration in seconds (5, 10, 15)
    start_time: Optional[float] = None  # V2V trim start time in seconds

class Task(TaskBase):
    id: int
    user_id: int
    status: str
    progress: int
    input_s3_key: Optional[str] = None
    output_s3_key: Optional[str] = None
    is_public: bool = False
    duration: Optional[int] = None
    created_at: datetime
    
    # Computed fields
    input_image_url: Optional[str] = None
    output_url: Optional[str] = None
    reference_image_url: Optional[str] = None
    first_frame_url: Optional[str] = None
    error_reason: Optional[str] = None
    is_favorited: bool = False
    owner: Optional[TaskOwner] = None
    queue_position: Optional[int] = None
    
    # Reaction & comment counts (attached by API)
    reaction_counts: Optional[dict] = None
    user_reactions: Optional[List[str]] = None
    comment_count: int = 0

    # Explore vote (attached by API)
    explore_vote_count: int = 0
    has_explore_voted: bool = False


    @validator('created_at')
    def enforce_utc_timezone(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v
    class Config:
        from_attributes = True

class PaymentRequest(BaseModel):
    user_id: int
    product_type: str # month, quarter, year
    amount: float

class SubscriptionConfirm(BaseModel):
    subscription_id: str
    bundle: bool = False

class UserList(BaseModel):
    total: int
    items: List[User]

class TaskList(BaseModel):
    total: int
    items: List[Task]


class DailyStats(BaseModel):
    date: str
    count: int
    paid_user_count: int = 0
    total_revenue: float = 0.0

class CountryStat(BaseModel):
    country_code: str
    country_name: str
    user_count: int

class PaymentCountryStat(BaseModel):
    country_code: str
    country_name: str
    total_amount: float
    transaction_count: int

class ChatMessageBase(BaseModel):
    content: str

class ChatMessageCreate(ChatMessageBase):
    pass

class ChatMessage(ChatMessageBase):
    id: int
    user_id: int
    created_at: datetime
    # We return a simplified user object or just the mobile/level
    user_mobile: Optional[str] = None 
    user_vip: Optional[int] = 0
    is_hidden: bool = False

    @validator('created_at')
    def enforce_utc(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

    class Config:
        from_attributes = True


class UserEventCreate(BaseModel):
    event_name: str
    event_params: Optional[str] = None
    session_id: Optional[str] = None

class UserEvent(BaseModel):
    id: int
    user_id: Optional[int] = None
    event_name: str
    event_params: Optional[str] = None
    session_id: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


# ============================================================
# Credits System Schemas
# ============================================================

class UserCredits(BaseModel):
    credits: int = 0
    free_credits: int = 0
    paid_credits: int = 0
    credits_total_purchased: int = 0
    credits_total_earned: int = 0
    credits_total_spent: int = 0
    nearest_expiry: Optional[str] = None
    nearest_expiry_amount: int = 0

    class Config:
        from_attributes = True


class CreditTransactionOut(BaseModel):
    id: int
    amount: int
    balance_after: int
    type: str
    is_free: bool = True
    expires_at: Optional[datetime] = None
    description: Optional[str] = None
    related_task_id: Optional[int] = None
    related_order_id: Optional[str] = None
    created_at: datetime

    @validator('created_at', 'expires_at')
    def enforce_utc_ct(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

    class Config:
        from_attributes = True


class CreditTransactionList(BaseModel):
    items: List[CreditTransactionOut]
    total: int


class CreditPackageOut(BaseModel):
    id: int
    name: str
    credits: int
    price_usd: float
    discount_label: Optional[str] = None
    sort_order: int = 0
    is_first_purchase: bool = False
    # VIP discount fields (populated per-request based on user's VIP level)
    vip_discount_pct: int = 0           # e.g. 5, 10, 15
    discounted_price: Optional[float] = None  # price after VIP discount
    first_purchase_eligible: Optional[bool] = None  # None if not first-purchase pkg

    class Config:
        from_attributes = True


class CreditPurchaseRequest(BaseModel):
    package_id: int
    provider: str = "paypal"    # "paypal" | "stripe"


# ============================================================
# Incentive System Schemas
# ============================================================

class StreakBonusItem(BaseModel):
    key: str
    days: int
    bonus: int
    unlocked: bool
    claimed: bool

class CalendarDay(BaseModel):
    date: str
    checked: bool
    streak_day: Optional[int] = None

class NextStreakBonus(BaseModel):
    target_day: int
    remaining_days: int
    bonus_credits: int

class CheckinStatusResponse(BaseModel):
    checked_in_today: bool
    current_streak: int
    total_checkins: int
    last_checkin_date: Optional[str] = None
    month_reset_date: str
    streak_bonuses: List[StreakBonusItem]
    next_streak_bonus: Optional[NextStreakBonus] = None
    calendar: List[CalendarDay]

class CheckinResponse(BaseModel):
    status: str
    checkin_date: str
    streak_day: int
    credits_daily: int
    streak_bonus_available: Optional[dict] = None
    month_reset_date: str
    spin_bonus_granted: bool = False

class StreakClaimRequest(BaseModel):
    streak_key: str

class StreakClaimResponse(BaseModel):
    status: str
    streak_key: str
    credits_granted: int
    message: str

class MilestoneItem(BaseModel):
    key: str
    threshold: int
    reward: int
    unlocked: bool
    claimed: bool
    claimed_at: Optional[str] = None

class NextMilestone(BaseModel):
    key: str
    threshold: int
    reward: int
    remaining: int
    progress_pct: float

class MilestonesResponse(BaseModel):
    total_spent: int
    milestones: List[MilestoneItem]
    next_milestone: Optional[NextMilestone] = None
    claimable_count: int

class MilestoneClaimRequest(BaseModel):
    milestone_key: str

class MilestoneClaimResponse(BaseModel):
    status: str
    milestone_key: str
    credits_granted: int
    message: str

# ============================================================
# Daily Task Schemas
# ============================================================

class DailyTaskItem(BaseModel):
    type: str
    title: str
    description: str
    icon: str
    reward: int
    threshold: int
    daily_limit: int
    progress: int
    claimed: int
    can_claim: bool
    next_claim_at: int

class DailyTaskStatusResponse(BaseModel):
    enabled: bool
    date: str
    tasks: List[DailyTaskItem]
    total_claimable: int
    ad_claim_wait_seconds: int = 5

class DailyTaskClaimRequest(BaseModel):
    task_type: str

class BrowseProgressRequest(BaseModel):
    count: int

class DailyTaskClaimResponse(BaseModel):
    status: str
    reward: int
    task_type: str
    claimed_count: int
    new_balance: int


class AchievementItem(BaseModel):
    key: str
    title: str
    description: str
    icon: str
    category: str
    threshold: int
    reward: int
    progress: int
    unlocked: bool
    claimed: bool

class AchievementStatusResponse(BaseModel):
    achievements: List[AchievementItem]
    total_claimable: int
    newly_unlocked: List[str] = []

class AchievementClaimRequest(BaseModel):
    achievement_key: str

class AchievementClaimResponse(BaseModel):
    status: str
    reward: int
    achievement_key: str
    new_balance: int


class IncentivePopupResponse(BaseModel):
    checkin: CheckinStatusResponse
    milestones: MilestonesResponse
    daily_tasks: Optional[DailyTaskStatusResponse] = None
    achievements: Optional[AchievementStatusResponse] = None
    total_claimable: int
    has_unclaimed: bool


# ============================================================
# Reactions & Comments Schemas
# ============================================================

class ReactionType(str, Enum):
    LIKE = "like"
    HEART = "heart"
    LAUGH = "laugh"
    CRY = "cry"
    LIGHTNING = "lightning"

class ToggleReactionRequest(BaseModel):
    reaction: ReactionType

class ReactionCounts(BaseModel):
    like: int = 0
    heart: int = 0
    laugh: int = 0
    cry: int = 0
    lightning: int = 0

class ReactionResponse(BaseModel):
    counts: ReactionCounts
    user_reactions: List[str] = []

class CommentCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    parent_id: Optional[int] = None

class CommentUser(BaseModel):
    id: int
    mobile: Optional[str] = None
    email: Optional[str] = None
    avatar_url: Optional[str] = None

    class Config:
        from_attributes = True

class CommentOut(BaseModel):
    id: int
    task_id: int
    user_id: int
    parent_id: Optional[int] = None
    content: str
    created_at: datetime
    user: Optional[CommentUser] = None
    replies: List["CommentOut"] = []
    is_op: bool = False

    @validator('created_at')
    def enforce_utc_comment(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

    class Config:
        from_attributes = True

class CommentListResponse(BaseModel):
    items: List[CommentOut]
    total: int
    has_more: bool


# ============================================================
# Notification Schemas
# ============================================================

class NotificationActor(BaseModel):
    id: int
    email: Optional[str] = None
    avatar_url: Optional[str] = None

    class Config:
        from_attributes = True

class NotificationOut(BaseModel):
    id: int
    type: str
    title: str
    body: Optional[str] = None
    related_task_id: Optional[int] = None
    related_comment_id: Optional[int] = None
    is_read: bool = False
    created_at: datetime
    actor: Optional[NotificationActor] = None

    @validator('created_at')
    def enforce_utc_notif(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

    class Config:
        from_attributes = True

class NotificationListResponse(BaseModel):
    items: List[NotificationOut]
    total: int
    unread_count: int

class MarkReadRequest(BaseModel):
    notification_ids: Optional[List[int]] = None


# ============================================================
# Spin Wheel Schemas
# ============================================================

class SpinPrizeItem(BaseModel):
    amount: int
    probability: float
    label: str = ""

class SpinStatusResponse(BaseModel):
    enabled: bool = True
    free_spins_remaining: int = 0
    free_spins_total: int = 1
    purchased_spins: int = 0
    paid_prizes: List[SpinPrizeItem] = []
    free_prizes: List[SpinPrizeItem] = []
    prices: dict = {}

class SpinResultResponse(BaseModel):
    prize_amount: int
    prize_type: str        # credits or extra_spin
    is_free: bool
    new_balance: int
    free_spins_remaining: int
    purchased_spins: int

class SpinPurchaseRequest(BaseModel):
    package_type: str      # single, pack_3, pack_5, pack_10
    provider: str = "paypal"    # "paypal" | "stripe"

class SpinPurchaseResponse(BaseModel):
    order_id: str = ""
    approval_url: str = ""
    package_type: str
    quantity: int
    amount_usd: float
    provider: str = "paypal"
    session_id: str = ""
    checkout_url: str = ""

class SpinCaptureRequest(BaseModel):
    order_id: str
    package_type: str

class SpinCaptureResponse(BaseModel):
    status: str
    purchased_spins: int
    quantity_added: int

class SpinLeaderboardEntry(BaseModel):
    username: str
    avatar_url: Optional[str] = None
    prize_amount: int
    created_at: Optional[datetime] = None

    @validator('created_at')
    def enforce_utc_lb(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

class SpinLeaderboardResponse(BaseModel):
    today_big_wins: List[SpinLeaderboardEntry] = []
    weekly_stars: List[SpinLeaderboardEntry] = []
    alltime_highs: List[SpinLeaderboardEntry] = []


# ===== Download Limit =====

class DownloadRequestSchema(BaseModel):
    task_id: int

class DownloadStatusResponse(BaseModel):
    is_vip: bool
    vip_level: int = 0      # 0=Free, 1=Silver, 2=Gold, 3=Platinum
    daily_limit: int         # -1 = unlimited
    used_today: int
    remaining: int           # -1 = unlimited
    image_cost: int = 1      # credits per image download
    video_cost: int = 3      # credits per video download
    image_remaining: int = 0 # -1 = unlimited
    video_remaining: int = 0 # -1 = unlimited
    image_used_today: int = 0
    video_used_today: int = 0
    ad_bonus_used: int = 0
    ad_bonus_limit: int = 0
    ad_bonus_remaining: int = 0


# ============================================================
# Promotion System Schemas
# ============================================================

class PromotionEventCreate(BaseModel):
    name: str
    event_type: str                          # DOUBLE | FLASH_SALE
    start_at: datetime
    end_at: datetime
    config: dict = {}
    target_audience: str = "ALL"             # ALL | VIP_ONLY | NEW_USER | PURCHASED


class PromotionEventOut(BaseModel):
    id: int
    name: str
    event_type: str
    status: str
    start_at: datetime
    end_at: datetime
    config: dict
    target_audience: str
    remaining_seconds: int = 0
    user_used_count: int = 0
    user_remaining_chances: int = 0
    user_purchased_packages: List[str] = []
    total_participations: int = 0

    class Config:
        from_attributes = True


class FlashPackageOut(BaseModel):
    """闪购专属包展示"""
    name: str
    credits: int
    original_price: float
    flash_price: float
    discount_pct: int                        # e.g. 55


class ActivePromotionsResponse(BaseModel):
    double_event: Optional[PromotionEventOut] = None
    flash_event: Optional[PromotionEventOut] = None
    flash_packages: List[FlashPackageOut] = []


class PromotionPurchaseRequest(BaseModel):
    package_id: Optional[int] = None         # for DOUBLE (regular pack)
    flash_package_index: Optional[int] = None # for FLASH_SALE (config index)
    event_id: Optional[int] = None
    provider: str = "paypal"    # "paypal" | "stripe"


class StripeSubscriptionRequest(BaseModel):
    vip_level: int    # 1=Silver, 2=Gold, 3=Platinum
    bundle: bool = False


# ===== Referral Leaderboard =====

class ReferralLeaderboardEntry(BaseModel):
    rank: int
    display_name: str
    avatar_url: Optional[str] = None
    referral_count: int
    reward_credits: int = 0

class ReferralLeaderboardResponse(BaseModel):
    week_start: str
    week_end: str
    leaderboard: List[ReferralLeaderboardEntry] = []
    my_rank: Optional[int] = None
    my_referral_count: int = 0
    rewards_granted: bool = False

class ReferralLeaderboardFullResponse(BaseModel):
    current_week: ReferralLeaderboardResponse
    previous_week: Optional[ReferralLeaderboardResponse] = None

# Admin version with full user info
class AdminReferralEntry(BaseModel):
    rank: int
    user_id: int
    email: Optional[str] = None
    mobile: Optional[str] = None
    display_name: str
    referral_count: int
    reward_credits: int = 0
    reward_granted: bool = False

class AdminReferralLeaderboardResponse(BaseModel):
    week_start: str
    week_end: str
    leaderboard: List[AdminReferralEntry] = []
    total_referrals: int = 0

class GrantRewardsRequest(BaseModel):
    week_start: str  # "2026-03-23"

class GrantRewardsResponse(BaseModel):
    week_start: str
    granted_count: int
    total_credits_granted: int


# ===== Global Announcements =====

class AnnouncementOut(BaseModel):
    id: int
    title: str
    body: str
    cta_text: Optional[str] = None
    cta_link: Optional[str] = None
    image_url: Optional[str] = None

class PendingAnnouncementResponse(BaseModel):
    announcement: Optional[AnnouncementOut] = None
    popup_delay_seconds: int = 3

class AnnouncementCreate(BaseModel):
    title: str
    body: str
    cta_text: Optional[str] = None
    cta_link: Optional[str] = None
    image_url: Optional[str] = None
    is_active: bool = True
    priority: int = 0
    target_audience: str = "all"  # all | email_only | google_only
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None

class AnnouncementUpdate(BaseModel):
    title: Optional[str] = None
    body: Optional[str] = None
    cta_text: Optional[str] = None
    cta_link: Optional[str] = None
    image_url: Optional[str] = None
    is_active: Optional[bool] = None
    priority: Optional[int] = None
    target_audience: Optional[str] = None
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None

class AdminAnnouncementOut(BaseModel):
    id: int
    title: str
    body: str
    cta_text: Optional[str] = None
    cta_link: Optional[str] = None
    image_url: Optional[str] = None
    is_active: bool
    priority: int
    target_audience: str = "all"
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None
    created_by_email: Optional[str] = None
    created_at: Optional[datetime] = None
    read_count: int = 0
    total_users: int = 0

class AdminAnnouncementListResponse(BaseModel):
    items: List[AdminAnnouncementOut] = []
    total: int = 0


# ============================================================
# Public User Profile Schemas
# ============================================================

class PublicUserProfile(BaseModel):
    id: int
    display_name: str = "User"
    avatar_url: Optional[str] = None
    is_vip: int = 0
    created_at: Optional[datetime] = None
    public_task_count: int = 0
    show_favorites: bool = False
    followers_count: int = 0
    following_count: int = 0
    is_following: bool = False

    @validator('created_at')
    def enforce_utc_pub(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

class PublicProfileResponse(BaseModel):
    user: PublicUserProfile
    tasks: List[Task] = []
    total: int = 0


class PrivacySettingsUpdate(BaseModel):
    show_favorites_publicly: bool


# ============================================================
# Follow System Schemas
# ============================================================

class FollowToggleResponse(BaseModel):
    is_following: bool
    followers_count: int
    following_count: int

class FollowUserItem(BaseModel):
    id: int
    display_name: str = "User"
    avatar_url: Optional[str] = None
    is_vip: int = 0
    is_following: bool = False

class FollowListResponse(BaseModel):
    items: List[FollowUserItem] = []
    total: int = 0
    has_more: bool = False


# ============================================================
# Post (UGC) Schemas
# ============================================================

class PostCreate(BaseModel):
    text_content: Optional[str] = Field(None, max_length=1000)
    media_type: Optional[str] = None       # IMAGE or VIDEO
    media_urls: List[str] = []             # CDN URLs
    media_s3_keys: List[str] = []          # S3 keys
    thumbnail_url: Optional[str] = None    # Video first-frame thumbnail

class PostOwner(BaseModel):
    id: int
    display_name: str = "User"
    avatar_url: Optional[str] = None
    is_vip: int = 0
    is_following: Optional[bool] = None

    class Config:
        from_attributes = True

class PostOut(BaseModel):
    id: int
    user_id: int
    text_content: Optional[str] = None
    media_type: Optional[str] = None
    media_urls: List[str] = []
    thumbnail_url: Optional[str] = None
    status: str = "PUBLISHED"
    like_count: int = 0
    comment_count: int = 0
    share_count: int = 0
    created_at: datetime
    owner: Optional[PostOwner] = None
    reaction_counts: Optional[dict] = None
    user_reactions: Optional[List[str]] = None

    @validator('created_at')
    def enforce_utc_post(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

    class Config:
        from_attributes = True

class PostCommentOut(BaseModel):
    id: int
    post_id: int
    user_id: int
    parent_id: Optional[int] = None
    content: str
    created_at: datetime
    user: Optional[CommentUser] = None
    replies: List["PostCommentOut"] = []
    is_op: bool = False

    @validator('created_at')
    def enforce_utc_post_comment(cls, v):
        if v and v.tzinfo is None:
            from datetime import timezone
            return v.replace(tzinfo=timezone.utc)
        return v

    class Config:
        from_attributes = True

class PostCommentListResponse(BaseModel):
    items: List[PostCommentOut]
    total: int
    has_more: bool
