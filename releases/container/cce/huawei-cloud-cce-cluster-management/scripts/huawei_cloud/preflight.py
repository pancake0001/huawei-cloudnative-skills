"""Read-only preparation for cluster and node-pool operations."""

import json

from .hcloud_runner import resolve_credentials, run


def _context(params):
    ctx = resolve_credentials(params.get("ak"), params.get("sk"), params.get("project_id"), params["region"])
    if not ctx.ak or not ctx.sk:
        return None, {"success": False, "error": "Credentials not provided."}
    return ctx, None


def _query(ctx, params, service, operation, arguments):
    result = run(ctx, params["region"], service, operation, arguments)
    if not result.get("success"):
        return None, {"success": False, "error": f"{service} {operation} failed: {result.get('error', 'unknown error')}"}
    data = result.get("data")
    if not isinstance(data, dict):
        return None, {"success": False, "error": f"{service} {operation} returned an unexpected response"}
    return data, None


def _nonnegative(value, name):
    if isinstance(value, bool) or not str(value).isdigit():
        raise ValueError(f"{name} must be a non-negative integer")
    return int(value)


def _result(action, params, values, missing, **extra):
    return {"success": True, "action": action, "region": params["region"],
            "ready": not missing, "requires_confirmation": not missing,
            "missing_parameters": missing, "parameters": values, **extra}


def _discover(ctx, params, service, operation, arguments, key, warnings):
    result = run(ctx, params["region"], service, operation, arguments)
    data = result.get("data")
    items = data if isinstance(data, list) else data.get(key) if isinstance(data, dict) else None
    if not result.get("success") or not isinstance(items, list):
        warnings.append(f"Could not list {key}; request the value from the user.")
        return []
    return items


def prepare_cluster(params):
    ctx, error = _context(params)
    if error:
        return error
    values = {key: params[key] for key in ("cluster_name", "vpc_id", "subnet_id", "eni_subnet_id", "flavor_id", "cluster_version", "availability_zone", "container_network_cidr", "service_network_cidr", "description") if params.get(key)}
    values["cluster_type"] = params.get("cluster_type", "Turbo")
    values["container_network_type"] = params.get("container_network_type", "eni")
    if values["cluster_type"] not in ("Turbo", "CCE", "VirtualMachine"):
        return {"success": False, "error": "cluster_type must be Turbo or CCE"}
    missing = [key for key in ("cluster_name", "vpc_id", "subnet_id", "flavor_id") if not values.get(key)]
    candidates = {}
    warnings = []
    subnets = {}
    checks = {"cluster_name": "not_checked", "vpc_subnet": "not_checked", "cluster_flavor": "not_checked", "cluster_version": "not_checked", "availability_zone": "not_checked", "quota": "not_checked", "subnet_available_ips": "not_checked", "price": "not_checked"}
    if not values.get("vpc_id"):
        data, error = _query(ctx, params, "VPC", "ListVpcs", {})
        if error:
            return error
        candidates["vpcs"] = [{"id": item.get("id"), "name": item.get("name"), "cidr": item.get("cidr")} for item in data.get("vpcs", [])]
    else:
        data, error = _query(ctx, params, "VPC", "ShowVpc", {"vpc_id": values["vpc_id"]})
        if error:
            return error
        if not isinstance(data.get("vpc"), dict) or data["vpc"].get("id") != values["vpc_id"]:
            return {"success": False, "error": "VPC not found or returned an unexpected ID"}
        if not values.get("subnet_id"):
            data, error = _query(ctx, params, "VPC", "ListSubnets", {"vpc_id": values["vpc_id"]})
            if error:
                return error
            candidates["subnets"] = [{"id": item.get("id"), "name": item.get("name"), "cidr": item.get("cidr")} for item in data.get("subnets", [])]
        for key in ("subnet_id", "eni_subnet_id"):
            if not values.get(key):
                continue
            data, error = _query(ctx, params, "VPC", "ShowSubnet", {"subnet_id": values[key]})
            if error:
                return error
            subnet = data.get("subnet") or {}
            if subnet.get("id") != values[key] or subnet.get("vpc_id") != values["vpc_id"]:
                return {"success": False, "error": f"{key} does not belong to the specified VPC"}
            subnets[key] = {"id": subnet.get("id"), "available_ip_address_count": subnet.get("available_ip_address_count"), "status": subnet.get("status")}
        if values.get("subnet_id"):
            checks["vpc_subnet"] = "passed"
    if values.get("cluster_name"):
        data, error = _query(ctx, params, "CCE", "ListClusters", {})
        if error:
            return error
        clusters = data.get("items")
        if not isinstance(clusters, list):
            return {"success": False, "error": "CCE ListClusters returned an unexpected response; cannot check for duplicate names"}
        duplicates = [{"id": (item.get("metadata") or {}).get("uid"), "name": (item.get("metadata") or {}).get("name"), "phase": item.get("status", {}).get("phase") if isinstance(item.get("status"), dict) else None} for item in clusters if isinstance(item, dict) and (item.get("metadata") or {}).get("name") == values["cluster_name"]]
        if duplicates:
            return {"success": False, "error": "A cluster with this exact name already exists; inspect it before creating another", "existing_clusters": duplicates}
        checks["cluster_name"] = "passed"
        quota = run(ctx, params["region"], "CCE", "GetClusterQuota", {})
        quota_data = quota.get("data")
        resources = ((quota_data.get("quotas") or {}).get("resources") if isinstance(quota_data, dict) else None)
        entries = [item for item in resources if isinstance(item, dict) and item.get("type") == "cluster"] if isinstance(resources, list) else []
        if quota.get("success") and len(entries) == 1:
            limit, used = entries[0].get("quota"), entries[0].get("used")
            if isinstance(limit, int) and not isinstance(limit, bool) and isinstance(used, int) and not isinstance(used, bool) and limit >= 0 and used >= 0:
                if used >= limit:
                    return {"success": False, "error": "Cluster quota is exhausted", "quota": {"limit": limit, "used": used}}
                checks["quota"] = "cluster_quota_available"
                candidates["cluster_quota"] = {"limit": limit, "used": used}
            else:
                warnings.append("Cluster quota values could not be interpreted; check quota before creating.")
        else:
            warnings.append("Cluster quota could not be checked; check quota before creating.")
    flavors = _discover(ctx, params, "CCE", "GetClusterFlavorSpecs", {"clusterType": "VirtualMachine"}, "clusterFlavorSpecs", warnings)
    if not values.get("flavor_id"):
        candidates["cluster_flavors"] = [{"name": item.get("name"), "node_capacity": item.get("nodeCapacity")} for item in flavors if isinstance(item, dict)]
    elif flavors:
        matches = [item for item in flavors if isinstance(item, dict) and item.get("name") == values["flavor_id"]]
        if not matches:
            return {"success": False, "error": "flavor_id was not found in the region's cluster specification list"}
        checks["cluster_flavor"] = "listed_in_region"
        if values.get("availability_zone"):
            zones = {zone for master in matches[0].get("availableMasterFlavors", []) if isinstance(master, dict) for zone in master.get("azs", [])}
            if zones and values["availability_zone"] not in zones:
                return {"success": False, "error": "availability_zone is not listed for the selected cluster specification"}
            if zones:
                checks["availability_zone"] = "listed_for_flavor"
    if any(isinstance(item.get("available_ip_address_count"), int) for item in subnets.values()):
        checks["subnet_available_ips"] = "observed_not_capacity_validated"
    network = {"node_subnet_id": values.get("subnet_id"), "pod_eni_subnet_id": values.get("eni_subnet_id") or (values.get("subnet_id") if values["container_network_type"] == "eni" else None), "pod_subnet_fallback": bool(values["container_network_type"] == "eni" and not values.get("eni_subnet_id") and values.get("subnet_id")), "subnets": subnets, "eip": "not_requested_by_create_tool"}
    return _result("prepare_cce_cluster", params, values, missing, candidates=candidates,
                   warnings=warnings, parameters_complete=not missing, project_id=getattr(ctx, "project_id", None), checks=checks, network=network,
                   notes=["Select a supported cluster specification; the tool does not select one automatically.",
                          "Candidate lists may be incomplete; verify availability and pricing before confirming.",
                          "Cluster quota and observed subnet IP counts do not guarantee capacity; price and full quota checks may be unavailable.",
                          "This preview does not create resources."])


def prepare_nodepool(params):
    ctx, error = _context(params)
    if error:
        return error
    data, error = _query(ctx, params, "CCE", "ShowCluster", {"cluster_id": params["cluster_id"]})
    if error:
        return error
    spec = data.get("spec")
    if not isinstance(spec, dict):
        return {"success": False, "error": "CCE ShowCluster returned no cluster specification"}
    keys = ("nodepool_name", "flavor", "availability_zone", "root_volume_size", "root_volume_type", "subnet_id", "ssh_key", "os_type", "data_volumes", "autoscaling_enabled", "min_node_count", "max_node_count")
    values = {key: params[key] for key in keys if params.get(key)}
    values["cluster_id"] = params["cluster_id"]
    values["initial_node_count"] = params.get("initial_node_count", "1")
    values["os_type"] = params.get("os_type", "Huawei Cloud EulerOS 2.0")
    autoscaling = str(params.get("autoscaling_enabled", "false")).lower()
    if autoscaling not in ("true", "false"):
        return {"success": False, "error": "autoscaling_enabled must be true or false"}
    values["autoscaling_enabled"] = autoscaling
    allow_no_data_volumes = str(params.get("allow_no_data_volumes", "false")).lower()
    if allow_no_data_volumes not in ("true", "false"):
        return {"success": False, "error": "allow_no_data_volumes must be true or false"}
    values["allow_no_data_volumes"] = allow_no_data_volumes
    if not values.get("subnet_id") and isinstance(spec.get("hostNetwork"), dict):
        subnet = spec["hostNetwork"].get("subnet")
        if subnet:
            values["subnet_id"] = subnet
    try:
        _nonnegative(values["initial_node_count"], "initial_node_count")
        if values.get("root_volume_size") and _nonnegative(values["root_volume_size"], "root_volume_size") == 0:
            raise ValueError("root_volume_size must be greater than zero")
        volumes = []
        if values.get("data_volumes"):
            volumes = json.loads(values["data_volumes"])
            if not isinstance(volumes, list) or any(not isinstance(item, dict) for item in volumes):
                raise ValueError("data_volumes must be a JSON array of objects")
            for volume in volumes:
                if set(volume) - {"size", "type"} or "size" not in volume or "type" not in volume:
                    raise ValueError("each data_volumes item must contain only size and type")
                if _nonnegative(volume["size"], "data volume size") == 0 or not isinstance(volume["type"], str) or not volume["type"].strip():
                    raise ValueError("each data volume requires a positive size and non-empty type")
        if autoscaling == "true" and values.get("min_node_count") is not None and values.get("max_node_count") is not None:
            minimum = _nonnegative(values["min_node_count"], "min_node_count")
            maximum = _nonnegative(values["max_node_count"], "max_node_count")
            if minimum > maximum:
                raise ValueError("min_node_count cannot exceed max_node_count")
    except (ValueError, TypeError) as exc:
        return {"success": False, "error": str(exc)}
    missing = [key for key in ("nodepool_name", "flavor", "availability_zone", "root_volume_size", "root_volume_type") if not values.get(key)]
    if autoscaling == "true":
        missing.extend(key for key in ("min_node_count", "max_node_count") if not values.get(key))
    if not volumes and allow_no_data_volumes != "true":
        missing.append("data_volumes")
    candidates, warnings = {}, []
    if not volumes:
        warnings.append("No data disk is configured. CCE may require one depending on component storage and node configuration; supply data_volumes or explicitly set allow_no_data_volumes=true after checking compatibility.")
    if not values.get("availability_zone"):
        zones = _discover(ctx, params, "CCE", "GetAvaliableZone", {}, "zones", warnings)
        candidates["availability_zones"] = [{"id": zone.get("id"), "name": zone.get("displayName")} for zone in zones if isinstance(zone, dict)]
    if not values.get("flavor"):
        arguments = {"limit": 50}
        if values.get("availability_zone"):
            arguments["availability_zone"] = values["availability_zone"]
        flavors = _discover(ctx, params, "ECS", "ListFlavors", arguments, "flavors", warnings)
        candidates["node_flavors"] = [{"id": item.get("id"), "vcpus": item.get("vcpus"), "ram_mib": item.get("ram")} for item in flavors if isinstance(item, dict)]
    return _result("prepare_cce_nodepool", params, values, missing,
                   cluster={"id": params["cluster_id"], "name": (data.get("metadata") or {}).get("name"), "category": spec.get("category")},
                   login={"ssh_key_provided": bool(params.get("ssh_key")), "password_provided": bool(params.get("password"))},
                   checks={"flavor_zone_compatibility": "not_checked", "flavor_stock": "not_checked", "eni_compatibility": "not_checked", "os_compatibility": "not_checked", "disk_compatibility": "not_checked", "quota": "not_checked", "price": "not_checked"},
                   candidates=candidates, warnings=warnings,
                   notes=["Verify node flavor, zone, OS and disk compatibility and pricing before confirming.",
                          "Prefer an existing SSH key pair; passwords supplied as command arguments may be exposed in process listings or shell history.",
                          "If no SSH key or password is supplied, the execution tool uses CCE_NODE_PASSWORD if set; otherwise it generates a random password that is not returned and must be reset for password login.",
                          "This preview does not validate quotas or create resources."])


def prepare_nodepool_resize(params):
    ctx, error = _context(params)
    if error:
        return error
    data, error = _query(ctx, params, "CCE", "ListNodePools", {"cluster_id": params["cluster_id"]})
    if error:
        return error
    items = data.get("items")
    if not isinstance(items, list):
        return {"success": False, "error": "CCE ListNodePools returned an unexpected response"}
    target = params.get("nodepool_id")
    if not target:
        return _result("prepare_cce_nodepool_resize", params, {"cluster_id": params["cluster_id"]}, ["nodepool_id"],
                       candidates={"nodepools": [{"id": (p.get("metadata") or {}).get("uid"), "name": (p.get("metadata") or {}).get("name")} for p in items]})
    matches = [p for p in items if target in ((p.get("metadata") or {}).get("uid"), (p.get("metadata") or {}).get("name"))]
    if len(matches) != 1:
        return {"success": False, "error": "nodepool_id must match exactly one node pool in the target cluster"}
    pool = matches[0]
    status = pool.get("status") or {}
    raw_count = status.get("currentNode", status.get("currentNodeCount", status.get("current_node_count")))
    try:
        current = _nonnegative(raw_count, "current node count")
        phase = status.get("phase")
        if phase and str(phase).lower() not in ("active", "available", "running"):
            raise ValueError(f"node pool is not in a stable state ({phase}); retry after it stabilizes")
        for key in ("creatingNode", "deletingNode"):
            if status.get(key) is not None and _nonnegative(status[key], key) > 0:
                raise ValueError("node pool has nodes being created or deleted; retry after it stabilizes")
        supplied = [key for key in ("node_count", "add_count", "remove_count") if params.get(key) is not None]
        if len(supplied) > 1:
            raise ValueError("provide only one of node_count, add_count, or remove_count")
        if not supplied:
            return _result("prepare_cce_nodepool_resize", params, {"cluster_id": params["cluster_id"], "nodepool_id": (pool.get("metadata") or {}).get("uid"), "current_node_count": current}, ["node_count, add_count, or remove_count"])
        key = supplied[0]
        amount = _nonnegative(params[key], key)
        if key != "node_count" and amount == 0:
            raise ValueError(f"{key} must be greater than zero")
        desired = amount if key == "node_count" else current + amount if key == "add_count" else current - amount
        if desired < 0:
            raise ValueError("the requested reduction exceeds the current node count")
    except (ValueError, TypeError) as exc:
        return {"success": False, "error": str(exc)}
    metadata = pool.get("metadata") or {}
    return _result("prepare_cce_nodepool_resize", params,
                   {"cluster_id": params["cluster_id"], "nodepool_id": metadata.get("uid"), "nodepool_name": metadata.get("name"), "current_node_count": current, "node_count": desired, "change": desired - current}, [],
                   notes=["Re-run this preview immediately before confirmation; node count can change concurrently.",
                          "Scaling out may incur charges; scaling in may disrupt workloads or remove nodes."])


def prepare_node(params):
    """Reuse node-pool input checks for a direct node-creation preview."""
    count = _nonnegative(params.get('node_count', '1'), 'node_count')
    if count < 1:
        raise ValueError('node_count must be a positive integer')
    preview = prepare_nodepool({**params, 'nodepool_name': 'node-preview', 'initial_node_count': str(count), 'autoscaling_enabled': 'false'})
    if preview.get('success'):
        preview['action'] = 'prepare_cce_node'
        values = preview.get('parameters') or {}
        values.pop('nodepool_name', None)
        values.pop('initial_node_count', None)
        values.pop('autoscaling_enabled', None)
        values['node_count'] = str(count)
        preview['notes'].append('Direct node creation may incur charges; verify flavor, zone, disk and subnet before confirmation.')
    return preview
