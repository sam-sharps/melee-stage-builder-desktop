"""Exception-safe publication for the small files belonging to one build.

Callers serialize their builds and put the identifying summary last. This is
rollback on an ordinary failure, not an atomic multi-file filesystem commit.
"""
from pathlib import Path
import shutil
import tempfile


class PublicationRollbackError(RuntimeError):
    """A failed rollback retained its workspace for explicit recovery."""

    def __init__(self, directory: Path, original: BaseException, failures: list[str]):
        self.recovery_directory = directory
        super().__init__(
            f"Build publication failed: {original}. Could not restore: "
            f"{'; '.join(failures)}. Recovery files retained at {directory}"
        )


class PublicationWorkspace:
    def __init__(self, directory: Path, *, prefix: str):
        directory.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix=prefix, dir=directory))
        self.preserve = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self.preserve and not isinstance(exc, PublicationRollbackError):
            shutil.rmtree(self.root)


def publication_path(path: str | Path) -> Path:
    """Resolve the output directory while preserving the identity of the named output."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"Build output is a symbolic link: {path}")
    return path.parent.resolve() / path.name


class StagedOutputs(PublicationWorkspace):
    def __init__(self, directory: Path):
        super().__init__(directory, prefix=".build-")
        self.pending: dict[Path, Path] = {}
        self._sequence = 0

    def write(self, output: Path, content: bytes) -> Path:
        output = publication_path(output)
        if output.is_file() and output.read_bytes() == content:
            # The last staged value wins, including reverting to live bytes.
            self.pending.pop(output, None)
            return output
        candidate = self.root / f"candidate-{self._sequence}"
        self._sequence += 1
        candidate.write_bytes(content)
        self.pending[output] = candidate
        return candidate

    def commit(self, *, remove=(), verify=lambda: None, final_replace: tuple[Path, Path] | None = None):
        """Optionally publish a large candidate last, without copying its predecessor for rollback."""
        removals = [path for path in map(publication_path, remove) if path not in self.pending]
        backups = {}
        for index, path in enumerate([*self.pending, *removals]):
            if path.exists():
                backup = self.root / f"backup-{index}"
                shutil.copy2(path, backup)
                backups[path] = backup
        verify()
        changed = []
        try:
            for output, candidate in self.pending.items():
                candidate.replace(output)
                changed.append(output)
            for path in removals:
                path.unlink()
                changed.append(path)
            if final_replace is not None:
                candidate, destination = final_replace
                candidate.replace(destination)
        except BaseException as error:
            self.preserve = True
            failures = []
            for path in reversed(changed):
                backup = backups.get(path)
                try:
                    if backup is None:
                        path.unlink(missing_ok=True)
                    else:
                        backup.replace(path)
                except OSError as rollback_error:
                    failures.append(f"{path} from {backup}: {rollback_error}")
            if failures:
                raise PublicationRollbackError(self.root, error, failures) from error
            self.preserve = False
            raise
