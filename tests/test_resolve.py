from __future__ import annotations

from defdiff.model import CallStep

from .conftest import index_from


def steps(index, full):
    return [s for s in index.funcs[full].steps if isinstance(s, CallStep)]


def test_module_function_resolution():
    idx = index_from({"m.py": "def a():\n    b()\n\ndef b(): ...\n"})
    (call,) = steps(idx, "m.a")
    assert call.target == "m.b"
    assert call.key == "b"


def test_import_resolution():
    idx = index_from(
        {
            "pkg/util.py": "def helper(): ...\n",
            "pkg/main.py": "from pkg.util import helper\ndef run():\n    helper()\n",
        }
    )
    (call,) = steps(idx, "pkg.main.run")
    assert call.target == "pkg.util.helper"


def test_reexport_chase_through_init():
    idx = index_from(
        {
            "pkg/__init__.py": "from .impl import solve\n",
            "pkg/impl.py": "def solve(): ...\n",
            "app.py": "import pkg\ndef go():\n    pkg.solve()\n",
        }
    )
    (call,) = steps(idx, "app.go")
    assert call.target == "pkg.impl.solve"


def test_self_method_and_inheritance():
    idx = index_from(
        {
            "m.py": (
                "class Base:\n"
                "    def shared(self): ...\n"
                "class C(Base):\n"
                "    def run(self):\n"
                "        self.helper()\n"
                "        self.shared()\n"
                "    def helper(self): ...\n"
            )
        }
    )
    got = steps(idx, "m.C.run")
    assert [c.target for c in got] == ["m.C.helper", "m.Base.shared"]
    assert got[0].key == "C.helper"


def test_constructor_expands_to_init():
    idx = index_from(
        {
            "m.py": (
                "class Report:\n"
                "    def __init__(self):\n"
                "        self.prepare()\n"
                "    def prepare(self): ...\n"
                "def build():\n"
                "    return Report()\n"
            )
        }
    )
    (call,) = steps(idx, "m.build")
    assert call.key == "Report"
    assert call.target == "m.Report.__init__"


def test_param_annotation_drives_receiver_resolution():
    idx = index_from(
        {
            "writers.py": "class JsonWriter:\n    def write(self): ...\n",
            "run.py": (
                "from writers import JsonWriter\ndef go(writer: JsonWriter):\n    writer.write()\n"
            ),
        }
    )
    (call,) = steps(idx, "run.go")
    assert call.target == "writers.JsonWriter.write"
    assert call.inferred


def test_ctor_assignment_drives_receiver_resolution():
    idx = index_from(
        {
            "m.py": (
                "class Pipe:\n"
                "    def __init__(self): ...\n"
                "    def flush(self): ...\n"
                "def go():\n"
                "    p = Pipe()\n"
                "    p.flush()\n"
            )
        }
    )
    assert [c.target for c in steps(idx, "m.go")] == ["m.Pipe.__init__", "m.Pipe.flush"]


def test_self_attr_annotation_resolution():
    idx = index_from(
        {
            "m.py": (
                "class Engine:\n"
                "    def start(self): ...\n"
                "class Car:\n"
                "    engine: Engine\n"
                "    def drive(self):\n"
                "        self.engine.start()\n"
            )
        }
    )
    (call,) = steps(idx, "m.Car.drive")
    assert call.target == "m.Engine.start"
    assert call.inferred


def test_unique_suffix_inference_and_strict():
    files = {
        "a.py": "class Only:\n    def rare_method(self): ...\n",
        "b.py": "def go(x):\n    x.rare_method()\n",
    }
    (call,) = steps(index_from(files), "b.go")
    assert call.target == "a.Only.rare_method"
    assert call.inferred

    (call,) = steps(index_from(files, strict=True), "b.go")
    assert call.target is None
    assert call.key == ".rare_method"


def test_ambiguous_suffix_stays_leaf():
    files = {
        "a.py": "class A:\n    def solve(self): ...\n",
        "b.py": "class B:\n    def solve(self): ...\n",
        "c.py": "def go(x):\n    x.solve()\n",
    }
    (call,) = steps(index_from(files), "c.go")
    assert call.target is None
    assert call.key == ".solve"


def test_classmethod_factory_types_variable():
    idx = index_from(
        {
            "m.py": (
                "class Report:\n"
                "    @classmethod\n"
                "    def from_rows(cls): ...\n"
                "    def render(self): ...\n"
                "def go():\n"
                "    report = Report.from_rows()\n"
                "    report.render()\n"
            )
        }
    )
    assert [c.target for c in steps(idx, "m.go")] == [
        "m.Report.from_rows",
        "m.Report.render",
    ]


def test_external_import_stays_leaf_with_stable_key():
    idx = index_from({"m.py": "import numpy as np\ndef go():\n    np.zeros(3)\n"})
    (call,) = steps(idx, "m.go")
    assert call.target is None
    assert call.key == "numpy.zeros"
    assert call.label == "np.zeros"


def test_publicness():
    idx = index_from(
        {
            "pkg/_internal.py": "def helper(): ...\n",
            "pkg/api.py": "def public(): ...\ndef _private(): ...\n",
            "pkg/all.py": "__all__ = ['a']\ndef a(): ...\ndef b(): ...\n",
        }
    )
    assert not idx.funcs["pkg._internal.helper"].public
    assert idx.funcs["pkg.api.public"].public
    assert not idx.funcs["pkg.api._private"].public
    assert idx.funcs["pkg.all.a"].public
    assert not idx.funcs["pkg.all.b"].public


def test_resolve_entry_forms():
    idx = index_from({"pkg/m.py": "class C:\n    def run(self): ...\n\ndef solo(): ...\n"})
    assert idx.resolve_entry("pkg.m.C.run") == ["pkg.m.C.run"]
    assert idx.resolve_entry("C.run") == ["pkg.m.C.run"]
    assert idx.resolve_entry("run") == ["pkg.m.C.run"]
    assert idx.resolve_entry("solo()") == ["pkg.m.solo"]
