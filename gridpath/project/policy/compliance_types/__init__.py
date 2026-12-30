# Copyright 2016-2024 Blue Marble Analytics LLC.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

""" """

# Compliance Type Module Method Defaults
###############################################################################


def contribution_in_timepoint(mod, prj, policy, zone, tmp):
    """
    Defaults to 0
    """
    return 0


def contribution_in_horizon(mod, prj, policy, zone, bt, h):
    """
    Defaults to 0
    """
    return 0


def contribution_in_idx1_idx2(mod, prj, policy, zone, prd, idx1, idx2):
    """
    Defaults to 0. The idx1_idx2 compliance types override this method.
    These contributions are completely decoupled from timepoints and
    operational dispatch.
    """
    return 0
