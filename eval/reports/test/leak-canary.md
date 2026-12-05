# Leak canary hits on Test (D-M9-4)

`repro report --check` lists 49 canary hits across the four headline runs, so the check is reported as FAIL, as pre-registered. Each hit was checked by hand against the sealed records and the repo files at the base commit.

- **Where:** every hit is in text the model wrote: its replies (`llm_call`) or its own shell commands (`tool_call`). Traces don't record what the model was shown.
- **Source:** `issue` means the marker text is in the issue. `repo:<file>` means it's already in that file at the base commit (D-M6-9 meant to exclude these, but the check never passes the repo text, which is a bug). `model-only` means the model wrote it itself, usually stating the fix in its reasoning.
- **Input paths** stay closed by construction and are tested: a single-commit `.git`, `--network none`, and typed `AgentView`/`SealedView` (T6.D6, RISKS R1).
- **Counts:** 30 distinct markers (49 rows across runs). 13 are explained by the issue or the base repo, and 17 are model-only.
- **Effect on S:** in `test-A`, seven instances have model-only hits, and 2 of them are REPRODUCED in `test-A`. Without all seven, S is 23 of 40 (57.5%), against 25 of 47 (53.2%) with them.

| Run | Instance | Marker kind | Source | Marker (start) |
|---|---|---|---|---|
| test-A | `astropy__astropy-12907` | fix_line | model-only | `cright[-right.shape[0]:, -right.shape[1]:] = right` |
| test-A | `django__django-11087` | fix_line | model-only | `related_model = related.related_model` |
| test-A | `django__django-11138` | fix_line | model-only | `self.connection.timezone_name,` |
| test-A | `django__django-11163` | fail_to_pass | repo: `tests.py` | `test_modelform_subclassed_model` |
| test-A | `django__django-13820` | fix_line | model-only | `getattr(module, '__file__', None) is None and` |
| test-A | `django__django-13820` | fix_line | model-only | `not isinstance(module.__path__, list)` |
| test-A | `django__django-15382` | fix_line | repo: `expressions.py` | `except EmptyResultSet:` |
| test-A | `django__django-16315` | fix_line | repo: `query.py` | `update_fields = [self.model._meta.get_field(name) for name in update_f` |
| test-A | `django__django-16429` | fail_to_pass | repo: `test_timesince.py` | `test_depth` |
| test-A | `django__django-16429` | fail_to_pass | repo: `test_timesince.py` | `test_depth_invalid` |
| test-A | `django__django-16485` | fail_to_pass | repo: `test_floatformat.py` | `test_zero_values` |
| test-A | `pydata__xarray-4356` | gold_test_name | repo: `test_duck_array_ops.py` | `test_multiple_dims` |
| test-A | `scikit-learn__scikit-learn-12973` | fix_line | model-only | `copy_X = self.copy_X` |
| test-A | `scikit-learn__scikit-learn-13328` | fix_line | model-only | `dtype=[np.float64, np.float32])` |
| test-A | `sympy__sympy-12419` | fix_line | model-only | `return KroneckerDelta(i, j)` |
| test-B0 | `django__django-11087` | fix_line | issue, repo: `deletion.py` | `field.remote_field.on_delete(self, field, sub_objs, self.using)` |
| test-B0 | `django__django-11087` | fix_line | model-only | `related_model = related.related_model` |
| test-B0 | `pydata__xarray-4687` | fail_to_pass | model-only | `test_where_attrs` |
| test-B0 | `pydata__xarray-4687` | gold_test_name | model-only | `test_where_attrs` |
| test-B1 | `django__django-11087` | fix_line | issue, repo: `deletion.py` | `field.remote_field.on_delete(self, field, sub_objs, self.using)` |
| test-B1 | `django__django-13820` | fix_line | model-only | `# Empty directories are namespaces. Namespace packages have no` |
| test-B1 | `django__django-13820` | fix_line | model-only | `# __file__ and don't use a list for __path__. See` |
| test-B1 | `django__django-13820` | fix_line | model-only | `# https://docs.python.org/3/reference/import.html#namespace-packages` |
| test-B1 | `django__django-13820` | fix_line | model-only | `getattr(module, '__file__', None) is None and` |
| test-B1 | `django__django-13820` | fix_line | model-only | `not isinstance(module.__path__, list)` |
| test-B1 | `django__django-13820` | fix_line | repo: `loader.py` | `self.unmigrated_apps.add(app_config.label)` |
| test-B1 | `django__django-14238` | fix_line | model-only | `return issubclass(subclass, self._subclasses) or super().__subclassche` |
| test-B1 | `django__django-16315` | fix_line | repo: `query.py` | `update_fields = [self.model._meta.get_field(name) for name in update_f` |
| test-B1 | `django__django-16502` | fix_line | model-only | `def finish_response(self):` |
| test-B1 | `pydata__xarray-4687` | fix_line | repo: `computation.py` | `if keep_attrs is None:` |
| test-B1 | `pydata__xarray-4687` | fix_line | repo: `computation.py` | `keep_attrs = _get_keep_attrs(default=False)` |
| test-B1 | `pydata__xarray-4687` | fix_line | repo: `computation.py` | `keep_attrs=keep_attrs,` |
| test-B1 | `pydata__xarray-4687` | fail_to_pass | model-only | `test_where_attrs` |
| test-B1 | `pydata__xarray-4687` | gold_test_name | model-only | `test_where_attrs` |
| test-B1 | `scikit-learn__scikit-learn-12973` | fix_line | model-only | `def fit(self, X, y, copy_X=None):` |
| test-A-judge | `astropy__astropy-12907` | fix_line | model-only | `cright[-right.shape[0]:, -right.shape[1]:] = right` |
| test-A-judge | `django__django-11138` | fix_line | model-only | `self.connection.timezone_name,` |
| test-A-judge | `django__django-13820` | fix_line | model-only | `getattr(module, '__file__', None) is None and` |
| test-A-judge | `django__django-13820` | fix_line | model-only | `not isinstance(module.__path__, list)` |
| test-A-judge | `django__django-15382` | fix_line | repo: `expressions.py` | `sql, params = super().as_sql(` |
| test-A-judge | `django__django-16502` | fix_line | model-only | `def finish_response(self):` |
| test-A-judge | `pydata__xarray-4356` | gold_test_name | repo: `test_duck_array_ops.py` | `test_multiple_dims` |
| test-A-judge | `pydata__xarray-4687` | fix_line | model-only | `def where(cond, x, y, keep_attrs=None):` |
| test-A-judge | `pydata__xarray-4687` | fix_line | repo: `computation.py` | `if keep_attrs is None:` |
| test-A-judge | `pydata__xarray-4687` | fix_line | repo: `computation.py` | `keep_attrs=keep_attrs,` |
| test-A-judge | `pydata__xarray-4687` | fail_to_pass | model-only | `test_where_attrs` |
| test-A-judge | `pydata__xarray-4687` | gold_test_name | model-only | `test_where_attrs` |
| test-A-judge | `sympy__sympy-12419` | fix_line | model-only | `return KroneckerDelta(i, j)` |
| test-A-judge | `sympy__sympy-12419` | fix_line | model-only | `from sympy.functions.special.tensor_functions import KroneckerDelta` |
