"""Start and stop recording a meeting on Linux. Reading how it is going is GET
/meetings/record, answered in service/meetings_api.py beside GET /meetings/{id}.

Starting opens the microphone, so it needs the kernel's proof that the card itself asked, as
/voice/listen does (api.from_the_card). Stopping only ends a recording, so it needs no more."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from service import meetings, voice
from service.linux.voice import capture, meeting
from service.linux.voice.api import from_the_card
from service.meetings_api import _native_only, _refuse

router = APIRouter(prefix="/meetings/record", dependencies=[Depends(_native_only)])


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr = Field(default="", max_length=400)
    system_audio: StrictBool = False
    audio_destination: StrictStr | None = Field(default=None, max_length=400)    # where the person was told it goes


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.post("", dependencies=[Depends(from_the_card)])
async def record(body: Record) -> dict:
    try:
        told = {"told": body.audio_destination} if "audio_destination" in body.model_fields_set else {}
        return await meeting.start(body.title, body.system_audio, **told)
    except (capture.CaptureError, meetings.SentElsewhere) as error:
        raise HTTPException(409, str(error)) from None
    except (meetings.MeetingError, voice.VoiceUnavailable) as error:
        raise _refuse(error) from None


@router.post("/stop")
async def stop(_body: Empty) -> dict:
    return await meeting.stop()
