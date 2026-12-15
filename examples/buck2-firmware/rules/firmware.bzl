"""Hermetic Buck2 rules for Cortex-M4 freestanding firmware and host simulation tests."""

def _firmware_obj_impl(ctx):
    out = ctx.actions.declare_output(ctx.attrs.name + ".o")
    args = cmd_args([
        "arm-none-eabi-gcc",
        "-mcpu=cortex-m4",
        "-mthumb",
        "-ffreestanding",
        "-nostdlib",
        "-fno-builtin",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fdata-sections",
        "-ffunction-sections",
        "-Iinclude",
        "-c",
        ctx.attrs.src,
        "-o",
        out.as_output(),
    ], hidden = ctx.attrs.headers)
    for flag in ctx.attrs.cflags:
        args.add(flag)
    ctx.actions.run(
        args,
        category = "arm_cc",
        identifier = ctx.attrs.name,
        env = {"LC_ALL": "C"},
    )
    return [DefaultInfo(default_output = out)]

firmware_obj = rule(
    impl = _firmware_obj_impl,
    attrs = {
        "src": attrs.source(),
        "headers": attrs.list(attrs.source(), default = []),
        "cflags": attrs.list(attrs.string(), default = []),
    },
)

def _firmware_image_impl(ctx):
    elf = ctx.actions.declare_output(ctx.attrs.name + ".elf")
    bin_out = ctx.actions.declare_output(ctx.attrs.name + ".bin")

    objs = [dep[DefaultInfo].default_outputs[0] for dep in ctx.attrs.objs]
    link_args = cmd_args([
        "arm-none-eabi-gcc",
        "-mcpu=cortex-m4",
        "-mthumb",
        "-nostdlib",
        "-Wl,--gc-sections",
        "-Wl,--build-id=none",
        "-T",
        ctx.attrs.linker_script,
        "-o",
        elf.as_output(),
    ])
    link_args.add(objs)
    link_args.add("-lgcc")
    ctx.actions.run(
        link_args,
        category = "arm_ld",
        identifier = ctx.attrs.name,
        env = {"LC_ALL": "C"},
    )

    objcopy_args = cmd_args([
        "arm-none-eabi-objcopy",
        "-O",
        "binary",
        elf,
        bin_out.as_output(),
    ])
    ctx.actions.run(
        objcopy_args,
        category = "arm_objcopy",
        identifier = ctx.attrs.name,
        env = {"LC_ALL": "C"},
    )
    return [DefaultInfo(default_output = bin_out, sub_targets = {"elf": [DefaultInfo(default_output = elf)]})]

firmware_image = rule(
    impl = _firmware_image_impl,
    attrs = {
        "objs": attrs.list(attrs.dep()),
        "linker_script": attrs.source(),
    },
)

def _host_sim_obj_impl(ctx):
    out = ctx.actions.declare_output(ctx.attrs.name + ".o")
    args = cmd_args([
        "gcc",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-DHOST_SIM=1",
        "-Iinclude",
        "-c",
        ctx.attrs.src,
        "-o",
        out.as_output(),
    ], hidden = ctx.attrs.headers)
    ctx.actions.run(
        args,
        category = "host_cc",
        identifier = ctx.attrs.name,
        env = {"LC_ALL": "C"},
    )
    return [DefaultInfo(default_output = out)]

host_sim_obj = rule(
    impl = _host_sim_obj_impl,
    attrs = {
        "src": attrs.source(),
        "headers": attrs.list(attrs.source(), default = []),
    },
)

def _host_sim_verify_impl(ctx):
    bin_out = ctx.actions.declare_output(ctx.attrs.name + ".bin")
    report = ctx.actions.declare_output(ctx.attrs.name + ".report.txt")
    objs = [dep[DefaultInfo].default_outputs[0] for dep in ctx.attrs.objs]

    link_args = cmd_args(["gcc", "-O2", "-o", bin_out.as_output()])
    link_args.add(objs)
    link_args.add("-lm")
    ctx.actions.run(
        link_args,
        category = "host_ld",
        identifier = ctx.attrs.name,
        env = {"LC_ALL": "C"},
    )

    run_args = cmd_args([
        "/bin/sh",
        "-c",
        cmd_args(bin_out, format = "./{} > \"$1\""),
        "--",
        report.as_output(),
    ])
    ctx.actions.run(
        run_args,
        category = "sim_verify",
        identifier = ctx.attrs.name,
        env = {"LC_ALL": "C"},
    )
    return [DefaultInfo(default_output = report, sub_targets = {"bin": [DefaultInfo(default_output = bin_out)]})]

host_sim_verify = rule(
    impl = _host_sim_verify_impl,
    attrs = {
        "objs": attrs.list(attrs.dep()),
    },
)
