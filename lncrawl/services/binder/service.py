from functools import cached_property
import logging
import shutil
from threading import Event
from typing import Callable, Dict, Optional, Sequence, Set

from ... import is_workspace
from ...context import ctx
from ...dao import Artifact, LanguageCode, OutputFormat
from ...exceptions import ServerErrors
from ...utils.file_tools import safe_filename
from .epub import make_epub

logger = logging.getLogger(__name__)

requires_zip = {OutputFormat.json, OutputFormat.text}
archive_maker: Dict[OutputFormat, Callable[..., None]] = {OutputFormat.epub: make_epub}
if not is_workspace:
    from .calibre import convert_epub
    from .json import make_json
    from .text import make_text

    archive_maker[OutputFormat.json] = make_json
    archive_maker[OutputFormat.text] = make_text
    for fmt in OutputFormat:
        archive_maker.setdefault(fmt, convert_epub)


class BinderService:
    def __init__(self):
        pass

    @cached_property
    def depends_on_epub(self) -> Set[OutputFormat]:
        return set(archive_maker) - requires_zip - {OutputFormat.epub}

    @cached_property
    def available_formats(self) -> Set[OutputFormat]:
        all_formats = set(archive_maker)
        if not is_workspace:
            from .calibre import is_calibre_available

            if not is_calibre_available():
                return all_formats - self.depends_on_epub
        return all_formats

    def make_artifact(
        self,
        novel_id: str,
        novel_title: str,
        format: OutputFormat,
        job_id: Optional[str] = None,
        user_id: Optional[str] = None,
        epub: Optional[Artifact] = None,
        language: Optional[LanguageCode] = None,
        volume: Optional[int] = None,
        signal=Event(),
        chapter_ids: Optional[Sequence[str]] = None,
        strict: bool = False,
        max_output_bytes: Optional[int] = None,
    ) -> Artifact:
        make = archive_maker.get(format)
        if not callable(make):
            raise ServerErrors.format_not_available

        file_name = safe_filename(novel_title).title()
        if volume is not None:
            file_name += f".Vol_{volume:03}"
        if language:
            file_name += f".{language}"
        file_name += f".{format}"
        if format in requires_zip:
            file_name += ".zip"

        artifact = Artifact(
            novel_id=novel_id,
            user_id=user_id,
            job_id=job_id,
            format=format,
            language=language,
            volume=volume,
            file_name=file_name,
        )

        working_dir = ctx.config.app.app_dir / "tmp" / artifact.id
        try:
            shutil.rmtree(working_dir, True)
            working_dir.mkdir(parents=True)
            extra_kwargs = {}
            if format == OutputFormat.epub:
                if chapter_ids is not None or strict:
                    extra_kwargs["chapter_ids"] = chapter_ids
                    extra_kwargs["strict"] = strict
                if max_output_bytes is not None:
                    extra_kwargs["max_output_bytes"] = max_output_bytes
            make(working_dir, signal=signal, artifact=artifact, epub=epub, **extra_kwargs)
            file = ctx.files.resolve(artifact.output_file)
            if file.is_file():
                artifact.file_size = file.stat().st_size
            if not is_workspace:
                with ctx.db.session() as sess:
                    sess.add(artifact)
                    sess.commit()
            return artifact
        finally:
            shutil.rmtree(working_dir, True)
