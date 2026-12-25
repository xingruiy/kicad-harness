"""A footprint library of one project: the writers with its folders filled in.

    lib = Library('parts', 'library/parts.pretty', project_dir)      # in fp-lib-table
    lib.footprint('MyPkg', 'descr (datasheet p.N)', 'tags', 3.9, 4.9, pads, model='project')
    lib.copy_stock('Resistor_SMD:R_0603_1608Metric', 'Resistor_SMD.3dshapes/R_0603_1608Metric.step')
    sheet.place('Device:R', at, ref='R1', footprint='parts:MyPkg')"""
import os
import shutil

from ..libraries import add_library, portable
from . import writer


class Library:
    """`path`: the .pretty folder, at any depth in the project folder `project_dir`.  Its 3D
    models go in the .3dshapes folder beside it; every path written is relative to
    ${KIPRJMOD}."""

    def __init__(self, name, path, project_dir, generator='kicad-harness'):
        self.name, self.project_dir = name, project_dir
        self.path = os.path.join(project_dir, path)
        self.models = os.path.splitext(self.path)[0] + '.3dshapes'
        self.generator = generator
        os.makedirs(self.path, exist_ok=True)
        add_library(project_dir, 'fp', name, self.path)

    def _write(self, func, *args, **kw):
        return func(*args, **{**dict(
            out=self.path, generator=self.generator, project_dir=self.project_dir,
            project_models=portable(self.models, self.project_dir)), **kw})

    def footprint(self, *args, **kw):
        """writer.footprint() into this library."""
        return self._write(writer.footprint, *args, **kw)

    def connector(self, *args, **kw):
        """writer.connector() into this library."""
        return self._write(writer.connector, *args, **kw)

    def wire_pads(self, *args, **kw):
        """writer.wire_pads() into this library."""
        return self._write(writer.wire_pads, *args, **kw)

    def copy_stock(self, fpid, model, **kw):
        """writer.copy_stock() into this library."""
        return writer.copy_stock(fpid, self.path, model, project_dir=self.project_dir, **kw)

    def model(self, source, name=None):
        """Copy a 3D model file beside the library; returns the path to give as `model=`."""
        os.makedirs(self.models, exist_ok=True)
        dst = os.path.join(self.models, name or os.path.basename(source))
        shutil.copyfile(source, dst)
        return portable(dst, self.project_dir)
