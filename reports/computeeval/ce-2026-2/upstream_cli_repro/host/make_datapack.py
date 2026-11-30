
import json, sys
from compute_eval.data.data_model import FileSolution, ReleaseVersion
from compute_eval.data.data_pack import SolutionDatapack
items = json.load(open(sys.argv[1]))
groups = sorted({it["group"] for it in items})
SolutionDatapack.create(sys.argv[2], [FileSolution(task_id=it["task_id"], files=it["files"]) for it in items],
                        ReleaseVersion.V2026_2, groups=groups)
print(len(items), "solutions,", len(groups), "groups")
