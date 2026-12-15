def _exec_platform_impl(ctx):
    cfg = ConfigurationInfo(constraints = {}, values = {})
    if ctx.attrs.remote:
        executor_config = CommandExecutorConfig(
            local_enabled = False,
            remote_enabled = True,
            remote_cache_enabled = True,
            use_limited_hybrid = False,
            remote_execution_use_case = "buck2-default",
            remote_execution_properties = {
                "OSFamily": "Linux",
            },
        )
    else:
        executor_config = CommandExecutorConfig(
            local_enabled = True,
            remote_enabled = False,
            remote_cache_enabled = False,
        )
    platform = ExecutionPlatformInfo(
        label = ctx.label.raw_target(),
        configuration = cfg,
        executor_config = executor_config,
    )
    return [
        DefaultInfo(),
        PlatformInfo(label = str(ctx.label.raw_target()), configuration = cfg),
        ExecutionPlatformRegistrationInfo(platforms = [platform]),
    ]

exec_platform = rule(
    impl = _exec_platform_impl,
    attrs = {
        "remote": attrs.bool(default = True),
    },
)
