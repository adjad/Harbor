"""Start and stop recording a meeting on Linux. Reading how it is going is GET
/meetings/record, answered in service/meetings_api.py beside GET /meetings/{id}."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from service import meetings, voice
from service.linux.voice import capture, meeting
from service.meetings_api import _native_only, _refuse

router = APIRouter(prefix="/meetings/record", dependencies=[Depends(_native_only)])


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr = Field(default="", max_length=400)
    system_audio: StrictBool = False


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.post("")
async def record(body: Record) -> dict:
    try:
        return await meeting.start(body.title, body.system_audio)
    except capture.CaptureError as error:
        raise HTTPException(409, str(error)) from None
    except (meetings.MeetingError, voice.VoiceUnavailable) as error:
        raise _refuse(error) from None


@router.post("/stop")
async def stop(_body: Empty) -> dict:
    return await meeting.stop()
