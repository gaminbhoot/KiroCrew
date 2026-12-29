"""Put a macOS update that lies ready beside the app in the app's place, once the app has ended.

mac-prepare.js gives this file to the app's own Python. `apart PROGRAM ...` becomes that program
(apart()), and `stamp NEW` prints what stamp() says of NEW. Else it puts NEW in. It imports all
it uses first: after the exchange its own library folder belongs to the new version.

    PID       the app that is quitting
    NEW       the unpacked new version, in a folder of its own on the same disk
    CHECKED   the stamp of NEW from just before its signature was checked
    APP       the installed app
    FRONT     "1" to open the app in front again, else behind what the person does by then
    REFUSED   file that gets the new version's name when it did not go in
    VERSION   that name
"""

import ctypes
import hashlib
import os
import select
import shutil
import subprocess
import sys
import time

RENAME_SWAP = 2
POSIX_SPAWN_SETEXEC = 0x40
# The app ends itself within 5 s of its quit (forceExitFailsafe in feed-lane.js). One that
# still runs after this was kept open, and is not replaced.
QUIT_LIMIT_S = 60
# The replaced version is deleted when the new one's start is over.
DELETE_AFTER_S = 30


def apart(command: list[str]) -> None:
    """Become `command`, which macOS then counts as an app of its own.

    It counts any other program that the app starts as the app itself, with the person's leave
    for the microphone and the screen, and an unpacked update can be changed after its check.
    Raises when macOS cannot do this, and then nothing has run.
    """
    libc = ctypes.CDLL(None)
    how = ctypes.c_void_p()
    libc.posix_spawnattr_init(ctypes.byref(how))
    libc.posix_spawnattr_setflags(ctypes.byref(how), ctypes.c_short(POSIX_SPAWN_SETEXEC))
    if libc.responsibility_spawnattrs_setdisclaim(ctypes.byref(how), 1):
        raise OSError("macOS does not start it as an app of its own")
    words = [os.fsencode(word) for word in command]
    names = [b"%s=%s" % pair for pair in os.environb.items()]
    failed = libc.posix_spawn(
        None,
        words[0],
        None,
        ctypes.byref(how),
        (ctypes.c_char_p * (len(words) + 1))(*words),
        (ctypes.c_char_p * (len(names) + 1))(*names),
    )
    raise OSError(failed, os.strerror(failed), command[0])


def wait_for_end(pid: int) -> bool:
    queue = select.kqueue()
    try:
        exits = select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)
        return bool(queue.control([exits], 1, QUIT_LIMIT_S))
    except ProcessLookupError:
        return True
    finally:
        queue.close()


def opened_again(app: str) -> bool:
    """Whether this person has opened the app since. Its files stay under a running app."""
    mine = ["/bin/ps", "-ww", "-U", str(os.getuid()), "-o", "command="]
    listed = subprocess.run(mine, stdout=subprocess.PIPE, encoding="utf-8", errors="replace")
    program = os.path.join(app, "Contents", "MacOS", "")
    return any(line.startswith(program) for line in listed.stdout.splitlines())


def stamp(app: str) -> str:
    """A text that is another one after any change to what is in `app`.

    Of everything in there it holds the name, the file id and the change time. Each write and
    each new permission sets the change time to now, and no program can set it back. `app`
    itself is left out, because the exchange changes its times.
    Raises OSError for what could be changed from elsewhere after the look: a link in the
    place of the app, a file with a second name, another disk that is mounted in it.
    """
    if os.path.islink(app):
        raise OSError(f"{app} is a link")
    disk = os.lstat(app).st_dev
    seen = hashlib.sha256()

    def look(folder: bytes) -> None:
        for entry in sorted(os.scandir(folder), key=lambda entry: entry.name):
            its = entry.stat(follow_symlinks=False)
            seen.update(b"%r %d %d\n" % (entry.name, its.st_ino, its.st_ctime_ns))
            is_folder = entry.is_dir(follow_symlinks=False)
            if its.st_dev != disk or (its.st_nlink > 1 and not is_folder):
                raise OSError(f"{entry.path!r} is in more than one place")
            if is_folder:
                look(entry.path)

    look(os.fsencode(app))
    return seen.hexdigest()


def exchange(new: str, app: str) -> None:
    """One rename for both, so there is an app at every moment, whatever ends this program."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(new), os.fsencode(app), RENAME_SWAP):
        raise OSError(ctypes.get_errno(), "the exchange was refused")


def put_in(new: str, checked: str, app: str) -> bool:
    """Exchange the two, and back again unless what is installed then is what was checked.

    Not before the exchange: only after it does nothing lie between the look and the use.
    When macOS refuses the way back, this program ends here and opens nothing.
    """
    try:
        exchange(new, app)
    except OSError as err:
        print(err, flush=True)
        return False
    try:
        same = stamp(app) == checked
    except OSError:
        same = False
    if not same:
        print("the update was changed after its check", flush=True)
        exchange(new, app)
    return same


def note(refused: str, version: str) -> None:
    """Leave this version to Squirrel from now on. The app opens without this note too."""
    try:
        with open(refused, "w", encoding="utf-8") as file:
            file.write(version)
    except OSError as err:
        print(err, flush=True)


def open_again(app: str, front: bool, came_in: bool) -> None:
    # -n: LaunchServices can still take the app that has just ended for a running one.
    # -g leaves the app behind, and the variable tells it to leave its window there (opened-behind.js).
    word = "with-update" if came_in else "without-update"
    options, says = ([], {}) if front else (["-g"], {"KIROCREW_OPENED_BEHIND": word})
    subprocess.run(["/usr/bin/open", "-n", *options, app], env=says)


def main(
    pid: str, new: str, checked: str, app: str, front: str, refused: str, version: str
) -> None:
    if not wait_for_end(int(pid)) or opened_again(app):
        return
    came_in = put_in(new, checked, app)
    if not came_in:
        note(refused, version)
    open_again(app, front == "1", came_in)
    # What lies at `new` now is the replaced version, or the one that was refused.
    time.sleep(DELETE_AFTER_S)
    os.setpriority(os.PRIO_DARWIN_PROCESS, 0, os.PRIO_DARWIN_BG)
    shutil.rmtree(new, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1] == "apart":
        apart(sys.argv[2:])
    elif sys.argv[1] == "stamp":
        print(stamp(sys.argv[2]))
    else:
        main(*sys.argv[1:])
