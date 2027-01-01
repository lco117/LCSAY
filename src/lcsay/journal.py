"""会话记录的后台服务：引擎把「一句定稿 + 它的音频」交过来，别的都在这里做。

文字按先后由写库线程写：引擎马上要用句号把译文挂回来，所以句号先占好，通常等它写完
（几毫秒）再返回；硬盘忙、一次提交卡住时就不等了，不然识别跟着停。裁静音、写录音、认人、
切多人句在另一个工作线程里，和翻译链路并行，慢了也不拖住出字。

麦克风只记文字和录音，从不提声纹。
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import wave
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path

import numpy as np

from . import recordings, speaker_models, speakers
from . import reidentify as relabel
from .history_store import RATE, HistoryStore, history_dir, read_wav
from .speakers import AssignResult, SpeakerBook, make_part
from .vad import SileroVadModel, Vad, default_model_path, speech_span
from .voiceprint import STATUS_MULTI, WINDOW_MIN, VoiceModels
from .vrchat_log import Room, VRChatRoster

log = logging.getLogger("journal")

MAX_BACKLOG = 20          # 认人排队超过这么多句就先只记录音
PURGE_EVERY = 50          # 每写这么多条录音清理一次
BACKUP_CHECK_S = 3600.0   # 一直开着时，隔这么久看一眼今天备份过没有
CLOSE_WAIT_S = 1.5
WRITE_WAIT_S = 0.25       # 识别线程最多等写库这么久
SLOW_WRITE_S = 2.0        # 写一次超过这么久就记进日志
KEEP_RECENT = 8           # 留最近这么多句的声音，等名牌的结果到了当声纹用
GB = 1024 ** 3


class Journal:
    def __init__(self, settings_provider, emit: Callable[[str, dict], None] | None = None,
                 transcribe: Callable[[np.ndarray], str] | None = None,
                 root: Path | None = None) -> None:
        self._settings = settings_provider
        self._emit = emit or (lambda _name, _payload: None)
        self._transcribe = transcribe
        self._root = root
        self._lock = threading.RLock()
        #: 声纹模型和分人状态一次只给一个线程用（工作线程与界面上的手动标记）
        self.speaker_lock = threading.Lock()
        self._store: HistoryStore | None = None
        self._session = ""
        self._opened = time.time()             # 软件打开的时刻
        self._models: VoiceModels | None = None
        self._models_failed = False
        self._models_key = ""
        self._rebuilding = False
        self._warned_missing = False
        self._settled = False                     # 这次启动后，拿证据对过一遍声纹库了
        self._vad: Vad | None = None
        #: 扬声器通道已经判过人声时，这里接着用它的结果；由引擎挂上
        self.make_vad: Callable[[], Vad] = lambda: SileroVadModel(default_model_path())
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        #: 要写进库里的，按先后做：(记日志用的名字, 做什么, 做完了放成没成功)
        self._writes: queue.Queue = queue.Queue()
        self._write_thread: threading.Thread | None = None
        self._write_lock = threading.Lock()
        self._closing = False
        self._saved = 0
        self._backup_seen = time.monotonic()      # 上次看备份够不够新是什么时候（启动时会看）
        self._remaking = False                    # 队里已经有一次「删了东西，重做备份」
        #: 最近几句的（音频, 声纹），只在工作线程里用。音频空着 = 混着别人的声音或太短，不能当样本
        self._recent: OrderedDict[int, tuple[np.ndarray | None, np.ndarray | None]] = OrderedDict()
        self._world_set = False
        self._started = 0.0                       # 本场第一句的时刻
        self._visit: tuple[str, float] | None = None
        self._visit_row = 0
        self._present = 0
        self._told_room: tuple[str, tuple[str, ...]] = ("", ())
        self._members: tuple[str, ...] = ()       # 已经写进这次进房记录的名单
        #: VRChat 房间名单（开关关着时什么都不读）
        self.roster = VRChatRoster(lambda: self._flag("vrchat_roster_enabled"),
                                   on_update=self._on_room)

    # ---------- 基础 ----------
    def _flag(self, name: str) -> bool:
        return bool(getattr(self._settings(), name, False))

    @property
    def store(self) -> HistoryStore:
        if (store := self._store) is not None:  # 开着就不用等锁：加载声纹模型时要占一两秒
            return store
        with self._lock:
            if self._store is None:
                self._store = HistoryStore(self._root)
                if self._store.recovery is not None:
                    self._emit("history_recovered", {"recovery": self._store.recovery})
            return self._store

    @property
    def session(self) -> str:
        """本次启动的会话号；还没说过话就是空串。"""
        return self._session

    def book(self) -> SpeakerBook:
        s = self._settings()
        speakers.configure(getattr(s, "speaker_caution", "safe"),
                           getattr(s, "speaker_new_after", 3), self.embed_profile().scale,
                           self._flag("named_voices_only"))
        speakers.set_presence(self._room_names)
        return SpeakerBook(self.store)

    def _room_names(self) -> set[str] | None:
        """房间里现在有谁；没开房间名单或还没读到房间就是 None。"""
        if not self._flag("vrchat_roster_enabled"):
            return None
        room = self.roster.room()
        return set(room.players) if room.world else None

    def embed_profile(self) -> speaker_models.EmbedModel:
        """设置里选的声纹模型。"""
        return speaker_models.embed_model(getattr(self._settings(), "speaker_embed", ""))

    def models(self) -> VoiceModels | None:
        """声纹模型：下载齐了才建；建失败只记一次，不反复试。

        设置里换了声纹模型就放掉旧的、换新的；库里存的声纹是旧模型算的，要先用存着的
        试听片段重算一遍，期间这里返回 None（不认人，字幕照常出）。
        """
        with self._lock:
            want = self.embed_profile().id
            if self._models is not None and self._models_key and self._models_key != want:
                self._models, self._models_failed = None, False
            if self._models is not None or self._models_failed or self._rebuilding:
                return None if self._rebuilding else self._models
            if not speaker_models.status(want)["installed"]:
                return None
            try:
                models = VoiceModels(speaker_models.embed_path(want),
                                     speaker_models.segmentation_path(),
                                     window_min=WINDOW_MIN * self.embed_profile().window_scale,
                                     vad=self.make_vad())
            except Exception as exc:  # noqa: BLE001
                self._models_failed = True
                log.warning("加载说话人识别模型失败：%s", exc)
                return None
            if self.store.meta("embed", "zh") != want:
                self._rebuilding = True
                threading.Thread(target=self._rebuild, args=(models, want),
                                 name="voiceprint-rebuild", daemon=True).start()
                return None
            self._models, self._models_key = models, want
            return self._models

    def _rebuild(self, models: VoiceModels, key: str) -> None:
        """用每条声纹存着的试听片段，按新模型重算；没有片段的丢掉（旧向量没法换算）。"""
        store, done, lost = self.store, 0, 0
        try:
            for row in store.prints():
                clip = None
                if row["audio"]:
                    try:
                        clip = read_wav(store.file(row["audio"]))
                    except (OSError, wave.Error, EOFError):
                        clip = None
                voice = models.voiced(clip) if clip is not None else None
                if voice is None or len(voice) < RATE // 2:
                    store.delete_print(row["id"])
                    lost += 1
                    continue
                store.set_print_vec(row["id"], models.embed(voice))
                done += 1
            store.drop_line_vectors()
            store.set_meta("embed", key)
            speakers.forget_piles()
            log.info("声纹模型换成 %s：重算了 %d 条声纹，%d 条没有片段已丢弃", key, done, lost)
        except Exception as exc:  # noqa: BLE001
            log.warning("重算声纹失败：%s", exc)
            with self._lock:
                self._rebuilding = False
                self._models_failed = True
            return
        with self._lock:
            self._models, self._models_key, self._rebuilding = models, key, False
        self._emit("speaker_embed_ready", {"key": key, "done": done, "lost": lost})

    def drop_models(self) -> None:
        """放掉声纹模型（删模型文件前）。"""
        with self._lock:
            self._models = None
            self._models_failed = False

    def reset_models(self) -> None:
        """模型刚下载好：忘掉之前的失败。"""
        with self._lock:
            self._models_failed = self._warned_missing = False

    # ---------- 引擎入口 ----------
    def line(self, channel: str, text: str, audio: np.ndarray | None = None,
             ago: float = 0.0) -> int | None:
        """记一句。返回句号；记录关着或写不了返回 None。`ago`：这段声音是几秒前说完的。

        硬盘忙的时候不等写完，句号照样给。"""
        text = (text or "").strip()
        if not text or self._closing or not self._flag("history_enabled"):
            return None
        pcm = None if audio is None or not len(audio) else np.array(audio, dtype=np.float32)
        seconds = 0.0 if pcm is None else len(pcm) / RATE
        began, room = time.time() - max(0.0, ago) - seconds, self.roster.room()
        try:
            number = self.store.claim_line()
        except Exception as exc:  # noqa: BLE001 - 记录失败不能影响出字
            log.warning("写会话记录失败：%s", exc)
            return None
        if self._writes.qsize() > MAX_BACKLOG:
            pcm = None                        # 硬盘一直没反应：声音不攒在内存里，文字照记

        def save() -> None:
            nonlocal number
            if not self._session:
                self._started = began
                self._session = self.store.new_session()
                self.store.set_span(self._session, self._opened)
            number = self.store.add_line(self._session, channel, text, ts=began, seconds=seconds,
                                         line=number)
            if pcm is not None:               # 没音频的句子等译文回来时再通知界面
                self._submit(("audio", number, channel, pcm))
            if not self._world_set and room.world:
                self.store.set_world(self._session, room.world)
                self._world_set = True
            self._record_world(room)
            if time.monotonic() - self._backup_seen >= BACKUP_CHECK_S:
                self._backup_seen = time.monotonic()
                self._submit(("backup", False))

        return None if self._write("写会话记录", save) is False else number

    # ---------- 写库 ----------
    def _write(self, what: str, job: Callable[[], object]) -> bool | None:
        """交给写库线程按先后做。返回成没成功；还没做完是 None。

        硬盘忙的时候一次提交能卡几十秒，所以最多等一小会儿；前面还排着没写完的就不等。"""
        done: queue.SimpleQueue[bool] = queue.SimpleQueue()
        with self._write_lock:
            if self._closing:
                return False
            if self._write_thread is None:
                self._write_thread = threading.Thread(target=self._writer, name="journal-write",
                                                      daemon=True)
                self._write_thread.start()
            behind = self._writes.unfinished_tasks > 0
            self._writes.put((what, job, done))
        try:
            return done.get(block=not behind, timeout=WRITE_WAIT_S)
        except queue.Empty:
            return None

    def _writer(self) -> None:
        while (item := self._writes.get()) is not None:
            what, job, done = item
            began, ok = time.monotonic(), False
            try:
                job()
                ok = True
            except Exception as exc:  # noqa: BLE001
                log.warning("%s失败：%s", what, exc)
            took = time.monotonic() - began
            if took >= SLOW_WRITE_S:
                log.warning("%s用了 %.1f 秒，多半是硬盘忙：这段时间的记录晚一点补上，字幕不受影响",
                            what, took)
            self._writes.task_done()            # 先销账再放行：等着的人接着交的下一件不算排队
            done.put(ok)
        self._writes.task_done()

    # ---------- VRChat 房间 ----------
    def _record_world(self, room: Room) -> bool:
        """换了房间就记一笔；同一次进房只更新「本来就在几人」。返回有没有写库。

        只在写库线程里调。"""
        if not self._session or not room.arrived_at or not room.world:
            return False
        visit = (room.world, room.arrived_at)
        if visit != self._visit:
            self._visit, self._present = visit, room.present
            self._visit_row = self.store.add_event(
                self._session, "world", room.world,
                max(room.arrived_at, self._started), room.present)
            self._members = ()
            self._record_members(room)
            return True
        changed = False
        if room.present != self._present:
            self._present = room.present
            self.store.set_event_count(self._visit_row, room.present)
            self._members = ()              # 刚进房那几秒人还在冒出来：名单跟着重写
            changed = True
        return self._record_members(room) or changed

    def _record_members(self, room: Room) -> bool:
        """开了「记进会话历史」才存名字；进房后才打开开关的，补上当时房间里的人。"""
        if self._members or not room.players or not self._flag("vrchat_events_enabled"):
            return False
        self._members = room.players
        self.store.set_event_members(self._visit_row, room.players)
        return True

    def _on_room(self, room: Room, events: list) -> None:
        """名单线程每轮调一次。别人的进出只在单独的开关打开时记。"""
        self._tell_room(room, events)
        if self._closing or not self._session or not self._flag("history_enabled"):
            return
        self._write("记录房间变化", lambda: self._save_room(room, events))

    def _save_room(self, room: Room, events: list) -> None:
        changed = self._record_world(room)
        if self._flag("vrchat_events_enabled"):
            for ts, kind, name in events:
                if ts >= self._started:
                    self.store.add_event(self._session, kind, name, ts)
                    changed = True
        if changed:
            self._changed()

    def _tell_room(self, room: Room, events: list) -> None:
        """房间或名单变了就发 `vrc_room`（给插件）；记不记历史不影响它。"""
        world = room.world if room.arrived_at else ""      # 还在加载：当作不在房间里
        seen = (world, room.players if world else ())
        if self._closing or (seen == self._told_room and not events):
            return
        self._told_room = seen
        self._emit("vrc_room", {"world": world, "players": seen[1], "events": events})

    def translated(self, line: int, dst: str) -> None:
        def save() -> None:
            self.store.add_translation(int(line), dst)
            self._changed()

        self._write("回填译文", save)

    def tag(self, line: int, name: str, seen: bool, lit: Mapping[str, float] | None = None,
            alone: str = "", only: bool = False) -> None:
        """看名牌认出这句是谁说的：记进历史，和声纹合在一起。不让记别人名字时不存。

        `name` 空着 = 名牌拿不准；`lit`：方向对得上、牌子亮着的人，合着声纹可能就认得出；
        `alone`：从头到尾只亮着谁一块牌子，这时名牌比声纹作准；`only`：房间里除了我只有他。"""
        if line and self._flag("history_enabled") and self._flag("vrchat_events_enabled"):
            job = ("tag", line, name, seen, dict(lit or {}), name if only else alone, only)
            self._write("记名牌", lambda: self._submit(job))     # 排在这一句的文字和声纹后面

    def _tag(self, line: int, name: str, seen: bool, lit: dict[str, float], alone: str,
             only: bool) -> None:
        audio, vec = self._recent.get(line, (None, None)) if self._flag("saves_voices") else (
            None, None)
        with self.speaker_lock:
            book = self.book()
            if only and not seen:               # 没看到牌子亮，只是没有别人
                changed = book.only(line, name, audio)
                who = name if changed else ""
            else:
                who = (book.judge(line, alone, lit, vec, alone=True) if alone
                       else book.judge(line, name, lit, vec))
                changed = book.tag(line, who, seen or who != name, audio, lit,
                                   alone=bool(alone)) if who else []
        if changed:
            self._labels(changed)
            self._changed()
        row = self.store.line(line)
        if name and not who and row is not None and not row["person"]:
            log.info("第 %d 句的声音不像名牌上那个人：不标", line)
            self._emit("speaker_name_guess", {"name": "", "line": line, "src": row["src"],
                                              "final": True})

    def backfill(self) -> None:
        """扬声器通道停下时回头补标一次。"""
        if self._session and self._flag("saves_voices"):
            self._submit(("backfill",))

    def maintain(self) -> None:
        """按保留天数和容量上限清理录音（启动时、改了设置时调）。"""
        self.roster.sync()
        if self._root is not None or (history_dir() / "history.db").is_file():
            self._submit(("purge",))

    def forget_backup(self) -> None:
        """用户删了会话或声音：备份里也不能还留着，丢掉旧的、马上重做一份。"""
        self.store.drop_backup()
        with self._lock:                          # 连着删好几样：排着的那次会一起算上
            if self._remaking:
                return
            self._remaking = True
        self._submit(("backup", True))

    # ---------- 重新识别一整场（界面的后台线程调） ----------
    def reidentify(self, session: str, allow_new: bool,
                   progress: Callable[[int, int], None],
                   cancelled: Callable[[], bool]) -> tuple[relabel.Report, relabel.Snapshot] | None:
        """有录音要重算、模型却还没下好时返回 None（顺手让界面去下载）。"""
        models = self.models()
        if models is None and any(r["audio"] for r in self.store.lines(session)
                                  if r["channel"] == "speaker"):
            self._emit("speaker_model_needed", {})
            return None
        result = relabel.reidentify(
            self.store, models, session, allow_new=allow_new,
            loose=self._flag("speaker_id_all"), lock=self.speaker_lock,
            transcribe=self._transcribe, progress=progress, cancelled=cancelled)
        self._changed()
        return result

    def undo_reidentify(self, snapshot: relabel.Snapshot) -> None:
        with self.speaker_lock:
            relabel.undo(self.store, snapshot)
        self._changed()

    # ---------- 手动标记（界面的后台线程调） ----------
    def assign(self, line: int, person: int | None, *,
               part: int | None = None, name: str = "") -> AssignResult:
        """`name`：给这次新建的人直接起名（从房间名单里点的）。"""
        models = self.models()
        with self.speaker_lock:
            result = self.book().assign(line, person, part=part, models=models)
            if name and result.person is not None:
                if result.created:
                    self.store.rename_person(result.person, name)
                self.store.set_vrc(result.person, name)       # 从房间名单点的：绑上这个名字
        self._changed()
        return result

    def undo(self, done: AssignResult) -> bool:
        models = self.models()
        with self.speaker_lock:
            ok = self.book().undo(done, models=models)
        self._changed()
        return ok

    # ---------- 工作线程 ----------
    def _submit(self, job: tuple) -> None:
        with self._lock:
            if self._closing:
                return
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._worker, name="journal", daemon=True)
                self._thread.start()
            self._jobs.put(job)

    def _worker(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                if job is None:
                    return
                if job[0] == "audio":
                    self._audio(*job[1:])
                elif job[0] == "tag":
                    self._tag(*job[1:])
                elif job[0] == "backfill":
                    self._backfill()
                elif job[0] == "purge":
                    self._purge()
                elif job[0] == "backup":
                    if job[1]:
                        with self._lock:          # 先放开再做：做到一半又删了的，要再来一次
                            self._remaking = False
                    self.store.back_up(force=job[1])
            except Exception as exc:
                log.warning("处理会话记录失败：%s", exc, exc_info=True)
            finally:
                self._jobs.task_done()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while self._writes.unfinished_tasks or self._jobs.unfinished_tasks:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    def _span(self, pcm: np.ndarray) -> tuple[int, int]:
        """真正在说话的是哪一段。"""
        if self._vad is None:
            self._vad = self.make_vad()
        start, stop = speech_span(self._vad, pcm) or (0, pcm.size)
        return (start, stop) if stop - start >= RATE // 10 else (0, len(pcm))

    def _audio(self, line: int, channel: str, pcm: np.ndarray) -> None:
        start, stop = self._span(pcm)
        pcm = pcm[start:stop]
        self.store.settle(line, start / RATE, len(pcm) / RATE)
        keep = self._flag("saves_self_audio" if channel == "mic" else "saves_audio")
        if keep:
            self.store.save_audio(line, pcm, str(getattr(
                self._settings(), "history_audio_format", recordings.DEFAULT)))
            self._saved += 1
            if self._saved % PURGE_EVERY == 0:
                self._purge()
        if (channel == "speaker" and self._flag("saves_voices") and not self._closing
                and self._jobs.qsize() <= MAX_BACKLOG):
            self._identify(line, pcm, keep)
        self._changed()

    def _identify(self, line: int, pcm: np.ndarray, keep: bool) -> None:
        models = self.models()
        if models is None:
            if not self._warned_missing:
                self._warned_missing = True
                self._emit("speaker_model_needed", {})      # 界面接到后自动下载
            return
        loose = self._flag("speaker_id_all")
        with self.speaker_lock:
            analysis = models.analyse(pcm, loose)
            book = self.book()
            if not self._settled:                       # 以前认错、留在库里的，先改过来
                self._settled = True
                book.settle()
            changed = book.observe(line, analysis, pcm)
        self._recent[line] = pcm if analysis.clean else None, analysis.vec
        while len(self._recent) > KEEP_RECENT:
            self._recent.popitem(last=False)
        self._labels(changed)
        # 开了「也分也标」就切开认人；没开时只在存了录音时切，供回放和手动标记
        if analysis.status == STATUS_MULTI and (loose or keep):
            self._split(line, pcm, models, book, loose, keep)

    def _split(self, line: int, pcm: np.ndarray, models: VoiceModels, book: SpeakerBook,
               loose: bool, keep: bool) -> None:
        with self.speaker_lock:
            spans = models.split(pcm, should_stop=lambda: self._closing, loose=loose)
        if not any(span.kind == "voice" for span in spans):
            return
        parts = [make_part(span) for span in spans]
        if self._transcribe is not None and keep:      # 分段文字只在能回放时看得到
            for part in parts:
                if part["kind"] == "voice" and not self._closing:
                    part["text"] = self._transcribe(pcm[part["s"]:part["e"]])
        row = self.store.line(line)
        if row is None:
            return
        with self.speaker_lock:
            if loose:
                book.match_parts(row["session"], parts)
            self.store.update_line(line, parts=parts)
        self._labels([line])

    def _backfill(self) -> None:
        with self.speaker_lock:
            changed = self.book().backfill(self._session, self._flag("speaker_id_all"))
        if changed:
            self._labels(changed)
            self._changed()

    def _purge(self) -> None:
        s = self._settings()
        freed = self.store.purge(int(getattr(s, "history_keep_days", 30)),
                                 int(float(getattr(s, "history_max_gb", 2.0)) * GB))
        voices = self.store.prune_unnamed(int(getattr(s, "unnamed_voices_keep_days", 0)))
        if voices:
            log.info("清理了 %d 个没起名的声音", voices)
        if freed or voices:
            if freed:
                log.info("清理了 %.1f MB 过期录音", freed / 1048576)
            self._changed()
        if not self._closing:
            self.store.back_up()

    # ---------- 事件 ----------
    def _changed(self) -> None:
        self._emit("history_changed", {"session": self._session})

    def _labels(self, lines: list[int]) -> None:
        for number in lines:
            row = self.store.line(number)
            if row is None or row["session"] != self._session:      # 以前的会话：字幕上早没有了
                continue
            # 整句没标人时看切出来的段：一句里认出几个人就一起挂上，只应了一两声的不算
            ids = [row["person"]] if row["person"] else speakers.talkers(row["parts"] or [])
            people = [p for p in (self.store.person(i) for i in dict.fromkeys(ids) if i)
                      if p is not None and p["number"]]
            if not people:
                continue
            first = people[0]
            self._emit("speaker_label", {
                "line": number, "src": row["src"], "person": first["id"],
                "number": first["number"], "name": first["name"], "vrc": first["vrc"],
                "how": row["how"],
                "also": [{"name": p["name"], "number": p["number"]} for p in people[1:]]})

    def close(self) -> None:
        def leave() -> None:
            if self._session:
                self.store.set_span(self._session, self._opened, time.time())

        if self._write_thread is not None:      # 一句都没记过就没有这一场
            self._write("记下退出时间", leave)
        with self._lock, self._write_lock:
            if self._closing:
                return
            self._closing = True
        self.roster.stop()
        running = [(thread, jobs) for thread, jobs in (
            (self._write_thread, self._writes), (self._thread, self._jobs))
            if thread is not None and thread.is_alive()]
        for _thread, jobs in running:
            jobs.put(None)
        for thread, _jobs in running:
            thread.join(timeout=CLOSE_WAIT_S)
        with self._lock:
            # 线程还卡在一次推理或写库里时不关库：让进程退出去收
            if self._store is not None and not any(t.is_alive() for t, _jobs in running):
                self._store.close()
                self._store = None
