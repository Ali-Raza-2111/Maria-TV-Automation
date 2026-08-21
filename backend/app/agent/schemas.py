"""Schemas for structured extraction."""

from datetime import datetime
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    # Optional: embedded widgets (e.g. the Shopify chat popup) may not generate
    # their own; the API assigns one and returns it in every response.
    session_id: str | None = None
    message: str

class ChatResponse(BaseModel):
    reply: str
    needs_human_handoff: bool
    session_id: str
    blocked: bool
    is_paused: bool = False

class LeadExtraction(BaseModel):
    """Data extracted from the conversation."""
    full_name: str | None = Field(default=None)
    phone_number: str | None = Field(default=None)
    email: str | None = Field(default=None)
    address: str | None = Field(default=None)
    suburb: str | None = Field(default=None)
    tv_sizes: list[int] | None = Field(default=None, description="List of TV sizes in inches")
    bracket_required: bool | None = Field(default=None)
    item_count: int | None = Field(default=None)
    service_type: str | None = Field(default="TV Mounting")

class ConversationStats(BaseModel):
    total: int
    active: int
    needs_attention: int
    handled: int
    with_phone_number: int

class ConversationOut(BaseModel):
    session_id: str
    full_name: str | None = None
    phone_number: str | None = None
    suburb: str | None = None
    tv_sizes: list[int] | None = None
    needs_human: bool
    handled: bool
    source: str = "web"
    last_customer_message: str | None = None
    created_at: datetime | str | None = None

    model_config = {"from_attributes": True}



class ConversationListOut(BaseModel):
    stats: ConversationStats
    conversations: list[ConversationOut]

class TranscriptMessage(BaseModel):
    role: str
    content: str

class TranscriptOut(BaseModel):
    session_id: str
    full_name: str | None = None
    source: str = "web"
    messages: list[TranscriptMessage]
    is_paused: bool = False
    draft_reply: str | None = None
    needs_human: bool = False

class HandledRequest(BaseModel):
    handled: bool

class SendMessageRequest(BaseModel):
    """A message Maria writes herself and sends straight to the customer —
    either approving an AI draft or replying manually to any conversation."""
    message: str

class LeadOut(BaseModel):
    session_id: str
    full_name: str | None = None
    phone_number: str | None = None
    email: str | None = None
    address: str | None = None
    suburb: str | None = None
    service_type: str | None = None
    item_count: int | None = None
    tv_sizes: list[int] | None = None
    bracket_required: bool | None = None
    quote_total: float | None = None
    status: str
    lead_temp: str | None = None
    needs_human: bool
    handled: bool
    notes: str | None = None
    source: str
    message_count: int
    last_customer_message: str | None = None
    created_at: datetime | str | None = None

    model_config = {"from_attributes": True}



class AgentAction(BaseModel):
    """The structured response from the AI Agent."""
    reply_to_customer: str = Field(description="The actual message to send to the customer.")
    needs_human_handoff: bool = Field(default=False, description="Set to True ONLY if the customer wants to book a date, complains, or asks a highly complex question Maria must handle.")
    ready_for_quote: bool = Field(default=False, description="Set to True if the customer has provided their TV size(s) and you are ready to give them an exact price.")
    quote_sent: bool = Field(default=False, description="Set to True if you have already included the exact price in your reply_to_customer.")
    tv_sizes: list[int] | None = Field(default=None, description="List of TV sizes in inches mentioned by the customer.")
    bracket_required: bool | None = Field(default=None, description="True if they need a bracket, False if they have one.")