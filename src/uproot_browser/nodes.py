"""
The backend-neutral model of what the browser shows.

A backend (uproot, a local directory, ...) wraps each of its objects in one of
these node classes. Everything else (tree printing, plotting, the TUI and
Dump & Quit) talks to the nodes only. A new format implements the abstract
members of the classes it needs; see :mod:`uproot_browser.backends`.
"""

from __future__ import annotations

__lazy_modules__ = {
    "awkward",
    "hist",
    "numpy",
    "pathlib",
    "rich.style",
    "rich.text",
    "textwrap",
    "uproot_browser",
    "uproot_browser.exceptions",
}

import dataclasses
import textwrap
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self, TypedDict

import awkward as ak
import hist
import numpy as np
from rich.style import Style
from rich.text import Text

from uproot_browser import progress
from uproot_browser.exceptions import EmptyTreeError

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

__all__ = (
    "FILE_VAR",
    "Column",
    "DataTree",
    "FailedNode",
    "Folder",
    "Histogram",
    "MetaDict",
    "Node",
    "Pair",
    "Plottable",
    "Root",
    "failed_meta",
    "fill_finite",
    "path_meta",
    "spec_name",
)


def __dir__() -> tuple[str, ...]:
    return __all__


class MetaDictRequired(TypedDict, total=True):
    label_text: Text
    label_icon: str


class MetaDict(MetaDictRequired, total=False):
    guide_style: str


FILE_VAR = "file"
"""The variable Dump & Quit binds the open file to."""


@dataclasses.dataclass(eq=False)
class Node(ABC):
    """
    An entry in the browser tree: a backend object and its place in the tree.

    Nodes compare by identity. Subclasses add behavior, not fields, so a class
    can mix several concepts (a branch with sub-branches is a Column and a
    Folder).
    """

    item: Any
    """The raw backend object. Expressions and Dump & Quit work on this."""
    parent: Folder | None = None
    key: str = ""
    """The name of this node in its parent; empty for the top of the tree."""

    @property
    def path(self) -> str:
        if self.parent is None:
            return "/"
        base = "" if self.parent.parent is None else self.parent.path
        return f"{base}/{self.key}"

    @property
    def name(self) -> str:
        """The display name, also used in plot titles."""
        return self.key

    @property
    def is_dir(self) -> bool:
        return False

    @property
    def children(self) -> list[Node]:
        return []

    @property
    def is_loaded(self) -> bool:
        """False while listing the children needs I/O (a file open, a remote listing)."""
        return True

    @abstractmethod
    def meta(self) -> MetaDict:
        """The icon and label shown in the tree."""

    def tree_args(self) -> dict[str, Any]:
        meta = self.meta()
        d: dict[str, Text | str] = {
            "label": Text.assemble(meta["label_icon"], meta["label_text"])
        }
        if "guide_style" in meta:
            d["guide_style"] = meta["guide_style"]
        return d

    def walk(self) -> Iterator[Node]:
        """Yield every descendant depth-first (not including self)."""
        for child in self.children:
            yield child
            yield from child.walk()

    def resolve(self, path: str) -> Node:
        """
        The node at a ``/`` or ``:`` separated path below this one. A key
        can contain the separators: the longest run that is a child is used.
        A key that fails to load gives a :class:`FailedNode`, so the selection
        can still be named in Dump & Quit.
        """
        node: Node = self
        rest = path.lstrip(_SEPARATORS)
        while rest:
            if isinstance(node, FailedNode):
                return node
            if not isinstance(node, Folder):
                msg = f"{node.path!r} has no children, cannot look up {rest!r}"
                raise KeyError(msg)
            key = _first_key(node, rest)
            node = node.child(key)
            rest = rest[len(key) :].lstrip(_SEPARATORS)
        return node

    def _ancestry(self) -> tuple[Root, list[str]]:
        """The root that opened the file and the keys from it down to this node."""
        keys: list[str] = []
        node: Node = self
        while not isinstance(node, Root):
            if node.parent is None:
                msg = f"{self.path!r} was not opened from a file"
                raise LookupError(msg)
            keys.append(node.key)
            node = node.parent
        return node, keys[::-1]

    @property
    def root(self) -> Root:
        """The nearest ancestor (or self) that opened a file."""
        return self._ancestry()[0]

    @property
    def keys_below_root(self) -> list[str]:
        return self._ancestry()[1]

    def bind_source(self, var: str = "item", file_var: str = FILE_VAR) -> str:
        """Source that binds ``var`` to this object, given the open file in ``file_var``."""
        root, keys = self._ancestry()
        return f"{var} = {root.lookup_source(file_var, keys)}"

    def data_tree(self) -> DataTree | None:
        """The columnar dataset this node belongs to (itself, if it is one)."""
        node: Node | None = self
        while node is not None:
            if isinstance(node, DataTree):
                return node
            node = node.parent
        return None

    def data_tree_source(
        self, var: str = "item", file_var: str = FILE_VAR
    ) -> str | None:
        """Source for :meth:`data_tree` given this object in ``var``, or None."""
        tree = self.data_tree()
        if tree is None:
            return None
        if tree is self:
            return var
        return tree.root.lookup_source(file_var, tree.keys_below_root)

    def close(self) -> None:  # noqa: B027
        """Release what this node opened; the default holds nothing."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        # The top of the tree owns the files, also for a ``path:key`` selection
        node: Node = self
        while node.parent is not None:
            node = node.parent
        node.close()


class Folder(Node):
    """A node with named children: a directory, a file, a TDirectory, a dataset."""

    @property
    def is_dir(self) -> bool:
        return True

    @abstractmethod
    def keys(self) -> list[str]:
        """The names of the direct children."""

    @abstractmethod
    def lookup(self, key: str) -> Node:
        """The child named ``key``, with this node as its parent."""

    def classname_of(self, key: str) -> str:  # noqa: ARG002
        """The type name of a child without loading it, for failed entries."""
        return ""

    def child(self, key: str) -> Node:
        """:meth:`lookup`, giving a :class:`FailedNode` for a key that fails to load."""
        try:
            return self.lookup(key)
        except Exception as err:  # noqa: BLE001
            try:
                classname = self.classname_of(key)
            except Exception:  # noqa: BLE001
                classname = ""
            return FailedNode(None, self, key, exception=err, classname=classname)

    @property
    def children(self) -> list[Node]:
        return [self.child(key) for key in sorted(self.keys())]


class Root(Node):
    """
    A node that opened a resource (a file). Dump & Quit starts from its
    :meth:`open_source`, and :meth:`close` releases it.
    """

    @abstractmethod
    def open_source(self, var: str) -> str:
        """Standalone source that binds ``var`` to this object (imports included)."""

    def lookup_source(self, file_var: str, keys: Sequence[str]) -> str:
        """Source for the object at ``keys`` below this root, bound to ``file_var``."""
        if not keys:
            return file_var
        return f"{file_var}[{'/'.join(keys)!r}]"

    @abstractmethod
    def close(self) -> None: ...


class DataTree(Folder):
    """A columnar dataset (TTree, RNTuple): columns sharing one entry count."""

    @property
    @abstractmethod
    def num_entries(self) -> int: ...


class Plottable(Node):
    """A node :func:`uproot_browser.plot.plot` can draw."""

    @property
    def plottable(self) -> bool:
        """
        Can plotting succeed? Some failures (like an empty branch) are only
        found by reading the data, so this is a necessary but not sufficient check.
        """
        return True

    @property
    def ndim(self) -> int:
        """The dimensions of the plotted histogram, without reading data."""
        return 1

    @abstractmethod
    def to_histogram(self, *, bins: int = 50) -> hist.Hist[Any]:
        """Build the histogram to draw."""

    @abstractmethod
    def dump_hist(self, *, width: int = 100) -> str:
        """Standalone source that rebuilds :meth:`to_histogram` as ``h`` from ``item``."""

    def title_source(self, var: str = "item") -> str:
        """An f-string source for the plot title (the flow count is omitted)."""
        return f'f"{{{var}.name}} -- Entries: {{np.sum(h.counts()):g}}"'


class Histogram(Plottable):  # pylint: disable=abstract-method
    """A stored histogram, any object with ``axes`` and ``to_hist()``."""

    @property
    def ndim(self) -> int:
        return len(self.item.axes)

    @property
    def plottable(self) -> bool:
        return self.ndim <= 2

    def to_histogram(self, *, bins: int = 50) -> hist.Hist[Any]:  # noqa: ARG002
        histogram: hist.Hist[Any] = self.item.to_hist()
        return histogram

    def dump_hist(self, *, width: int = 100) -> str:  # noqa: ARG002
        return "h = item.to_hist()"


class Column(Plottable):
    """A leaf that reads as an array: a branch, a field, a variable."""

    @property
    @abstractmethod
    def numeric(self) -> bool:
        """Does :meth:`read` give numbers (so it can be one axis of a 2D plot)?"""

    @property
    @abstractmethod
    def entry_count(self) -> int: ...

    @property
    @abstractmethod
    def typename(self) -> str: ...

    @abstractmethod
    def read(self) -> Any:
        """The values, as a numpy or awkward array."""

    @abstractmethod
    def read_source(self, var: str) -> str:
        """Source for :meth:`read` applied to the object bound to ``var``."""

    @property
    def plottable(self) -> bool:
        return self.numeric

    def to_histogram(self, *, bins: int = 50) -> hist.Hist[Any]:
        if not self.numeric:
            msg = (
                f"{self.name} ({self.typename}) contains values that cannot be plotted"
            )
            raise TypeError(msg)
        return fill_finite(self.read(), bins=bins, empty_msg=f"{self.name} is empty.")

    def dump_hist(self, *, width: int = 100) -> str:
        return textwrap.dedent(f"""\
            import awkward as ak
            import hist
            import numpy as np
            array = {self.read_source("item")}
            values = ak.ravel(array)
            finite = values[np.isfinite(values)]
            h = hist.numpy.histogram(finite, bins={width}, histogram=hist.Hist)""")


class Pair(Plottable):
    """Two columns filled together into a 2D histogram (x, y)."""

    def __init__(self, x: Node, y: Node) -> None:
        self.x = _column(x)
        self.y = _column(y)
        super().__init__((x.item, y.item))

    @property
    def name(self) -> str:
        return f"{self.y.name} vs {self.x.name}"

    @property
    def ndim(self) -> int:
        return 2

    @property
    def plottable(self) -> bool:
        return self.x.numeric and self.y.numeric

    def meta(self) -> MetaDict:
        return MetaDict(label_icon="📊 ", label_text=Text(self.name, style="bold"))

    def data_tree(self) -> DataTree | None:
        return self.x.data_tree()

    def data_tree_source(
        self, var: str = "item", file_var: str = FILE_VAR
    ) -> str | None:
        return self.x.data_tree_source(f"x_{var}", file_var)

    def to_histogram(self, *, bins: int = 50) -> hist.Hist[Any]:
        for column in (self.x, self.y):
            if not column.numeric:
                msg = f"{column.name} ({column.typename}) does not hold numbers for a 2D plot"
                raise TypeError(msg)
        x_entries, y_entries = self.x.entry_count, self.y.entry_count
        if x_entries != y_entries:
            msg = f"{self.x.name} has {x_entries} entries, but {self.y.name} has {y_entries}"
            raise ValueError(msg)
        with progress.span(0, 0.5):
            x_read = self.x.read()
        with progress.span(0.5, 1):
            y_read = self.y.read()
        # Awkward aligns regular dimensions from the right. Keep entries on
        # axis 0 by adding missing dimensions after the per-entry values.
        while x_read.ndim < y_read.ndim:
            x_read = x_read[..., None]
        while y_read.ndim < x_read.ndim:
            y_read = y_read[..., None]
        x_array, y_array = ak.broadcast_arrays(x_read, y_read)
        # Ravel keeps missing items inside lists. Let the joint finite mask
        # discard both coordinates of each missing pair.
        x = np.asarray(ak.fill_none(ak.ravel(x_array), np.nan), dtype=float)
        y = np.asarray(ak.fill_none(ak.ravel(y_array), np.nan), dtype=float)
        finite = np.isfinite(x) & np.isfinite(y)
        if not np.any(finite):
            msg = f"{self.name} has no finite values."
            raise EmptyTreeError(msg)
        filled: hist.Hist[Any] = hist.numpy.histogram2d(
            x[finite], y[finite], bins=bins, histogram=hist.Hist
        )
        filled.axes[0].label = self.x.name
        filled.axes[1].label = self.y.name
        return filled

    def dump_hist(self, *, width: int = 100) -> str:
        """Source using the columns bound to ``x_item`` and ``y_item``."""
        x_source = self.x.read_source("x_item")
        y_source = self.y.read_source("y_item")
        return textwrap.dedent(f"""\
            import awkward as ak
            import hist
            import numpy as np
            x, y = {x_source}, {y_source}
            while x.ndim < y.ndim:
                x = x[..., None]
            while y.ndim < x.ndim:
                y = y[..., None]
            x, y = ak.broadcast_arrays(x, y)
            x = np.asarray(ak.fill_none(ak.ravel(x), np.nan), dtype=float)
            y = np.asarray(ak.fill_none(ak.ravel(y), np.nan), dtype=float)
            finite = np.isfinite(x) & np.isfinite(y)
            h = hist.numpy.histogram2d(x[finite], y[finite], bins={width}, histogram=hist.Hist)
            h.axes[0].label = x_item.name
            h.axes[1].label = y_item.name""")

    def title_source(self, var: str = "item") -> str:
        return f'f"{{y_{var}.name}} vs {{x_{var}.name}} -- Entries: {{np.sum(h.counts()):g}}"'


@dataclasses.dataclass(eq=False)
class FailedNode(Node):
    """A key whose object could not be read (e.g. unsupported RooFit classes)."""

    exception: Exception = dataclasses.field(kw_only=True)
    classname: str = dataclasses.field(default="", kw_only=True)

    def meta(self) -> MetaDict:
        return failed_meta(self.name, self.classname, self.exception)


def _column(node: Node) -> Column:
    """``node`` as one axis of a :class:`Pair`; a failed entry re-raises its error."""
    if isinstance(node, FailedNode):
        raise node.exception
    if not isinstance(node, Column):
        msg = f"{node.name} does not hold numbers for a 2D plot"
        raise TypeError(msg)
    return node


_SEPARATORS = "/:"


def _first_key(folder: Folder, path: str) -> str:
    """The longest leading run of ``path`` that is a key of ``folder``, else its first segment."""
    ends = [i for i, char in enumerate(path) if char in _SEPARATORS]
    if not ends:
        return path
    keys = set(folder.keys())
    for end in (len(path), *reversed(ends)):
        if path[:end].partition(";")[0] in keys:
            return path[:end]
    return path[: ends[0]]


def failed_meta(name: str, classname: str, exception: Exception) -> MetaDict:
    """Meta for an entry that failed to load: name, type, and the error class."""
    label_text = Text.assemble(
        (f"{name} ", "bold"),
        (f"{classname} ", "italic") if classname else "",
        (f"({exception.__class__.__name__})", "red"),
    )
    return MetaDict(label_icon="‼️ ", label_text=label_text)


def spec_name(spec: str) -> str:
    """The last segment of a local path or a URL."""
    if "://" in spec:
        return spec.rstrip("/").rpartition("/")[2]
    return Path(spec).name


def path_meta(spec: str, icon: str) -> MetaDict:
    """Meta for a file or directory: its name, linked to the path or URL."""
    link = spec if "://" in spec else f"file://{Path(spec).resolve()}"
    return MetaDict(
        label_icon=icon,
        label_text=Text(spec_name(spec), style=Style(link=link)),
        guide_style="bold bright_blue",
    )


def _flatten_object_array(array: Any) -> Any:
    """Flatten the object array uproot gives for a jagged branch with library="np".

    Concatenating the inner arrays is much faster than ``ak.from_iter``, which
    stays as the fallback for deeper nesting.
    """
    flat = np.concatenate([np.ravel(x) for x in array]) if len(array) else array
    return ak.from_iter(array) if flat.dtype == object else flat


def fill_finite(array: Any, *, bins: int, empty_msg: str) -> hist.Hist[Any]:
    """Flatten ``array``, drop non-finite values, and fill a regular histogram."""
    if isinstance(array, np.ndarray) and array.dtype == object:
        array = _flatten_object_array(array)
    values = ak.ravel(array)
    # pylint: disable-next=unsubscriptable-object  # ak.ravel return is opaque to pylint
    finite = values[np.isfinite(values)]
    if len(finite) < 1:
        raise EmptyTreeError(empty_msg)
    filled: hist.Hist[Any] = hist.numpy.histogram(
        finite, bins=bins, histogram=hist.Hist
    )
    return filled
