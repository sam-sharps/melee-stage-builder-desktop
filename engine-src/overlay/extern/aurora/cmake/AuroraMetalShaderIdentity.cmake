# Only the shader generators, render configuration and linked graphics backend
# determine whether a completed Metal preparation can be reused across releases.
# The generated header has no build path, release version or timestamp.
if (CMAKE_SCRIPT_MODE_FILE)
    file(READ "${MANIFEST}" material)
    file(STRINGS "${SOURCE_LIST}" files)
    foreach (name IN LISTS files)
        if (NOT SHADER_BACKEND STREQUAL "D3D12" AND name STREQUAL "lib/gfx/pipeline_cache.cpp")
            # These single-line Windows hooks cannot participate in the Metal executable.
            # Hash every other byte, including additions to the shared scheduling code.
            file(READ "${SOURCE_ROOT}/${name}" source)
            string(REGEX REPLACE "#ifdef _WIN32 // D3D12 preparation\n[^\n]+\n#endif // D3D12 preparation\n" "" source "${source}")
            string(SHA256 digest "${source}")
        else ()
            file(SHA256 "${SOURCE_ROOT}/${name}" digest)
        endif ()
        string(APPEND material "\n${name}=${digest}")
    endforeach ()
    file(SHA256 "${BACKEND}" backend_digest)
    string(SHA256 result "${material}\nDawn=${backend_digest}")
    if (SHADER_BACKEND STREQUAL "D3D12")
        set(identity AuroraD3D12ShaderIdentity)
    else ()
        set(identity AuroraMetalShaderIdentity)
    endif ()
    file(CONFIGURE OUTPUT "${OUTPUT}"
        CONTENT "inline constexpr char @identity@[] = \"@result@\";\n" @ONLY)
    return()
endif ()

function(aurora_add_metal_shader_identity renderer backend)
    set(root "${CMAKE_CURRENT_SOURCE_DIR}")
    file(GLOB_RECURSE sources RELATIVE "${root}" CONFIGURE_DEPENDS
        "${root}/lib/dawn/*" "${root}/lib/gfx/*" "${root}/lib/gx/*" "${root}/lib/webgpu/*"
        "${root}/lib/dolphin/gx/*" "${root}/include/dolphin/gx.h" "${root}/include/dolphin/gx/*" "${root}/include/aurora/gfx.*"
        "${root}/include/aurora/texture.hpp" "${root}/include/aurora/webgpu.hpp"
        "${root}/lib/internal.hpp" "${root}/lib/sqlite_utils.hpp" "${root}/lib/rmlui/pipeline.*"
        "${root}/lib/rmlui/WebGPURenderInterface.*")
    list(FILTER sources INCLUDE REGEX "[.](cpp|c|h|hpp|mm|inc|metal|wgsl)$")
    set(shader_backend Metal)
    if (WIN32)
        set(shader_backend D3D12)
        list(APPEND sources "lib/platform/d3d12_preparation.hpp")
    endif ()
    list(SORT sources)
    string(JOIN "\n" source_list ${sources})
    list(TRANSFORM sources PREPEND "${root}/")
    set(output_dir "${CMAKE_CURRENT_BINARY_DIR}/metal-shader-identity/$<CONFIG>")
    set(source_file "${output_dir}/sources.txt")
    set(metadata "${output_dir}/config.txt")
    file(GENERATE OUTPUT "${source_file}" CONTENT "${source_list}\n")
    file(GENERATE OUTPUT "${metadata}" CONTENT
        "${shader_backend} shader identity v1\n${CMAKE_CXX_COMPILER_ID} ${CMAKE_CXX_COMPILER_VERSION}\n$<CONFIG>\n${CMAKE_SYSTEM_PROCESSOR}\n${CMAKE_OSX_ARCHITECTURES}\n${CMAKE_OSX_DEPLOYMENT_TARGET}\nRmlUi=${AURORA_ENABLE_RMLUI}\nZstd=${AURORA_CACHE_USE_ZSTD}\n")
    set(header "${output_dir}/aurora_metal_shader_identity.hpp")
    add_custom_command(OUTPUT "${header}"
        COMMAND "${CMAKE_COMMAND}" "-DSHADER_BACKEND=${shader_backend}" "-DMANIFEST=${metadata}" "-DSOURCE_LIST=${source_file}"
                "-DSOURCE_ROOT=${root}" "-DBACKEND=$<TARGET_FILE:${backend}>"
                "-DOUTPUT=${header}" -P "${CMAKE_CURRENT_FUNCTION_LIST_FILE}"
        DEPENDS ${sources} "${metadata}" "${source_file}" "$<TARGET_FILE:${backend}>"
                "${CMAKE_CURRENT_FUNCTION_LIST_FILE}"
        COMMENT "Identifying graphics sources and linked Dawn binary for Metal cache reuse"
        VERBATIM)
    target_sources(${renderer} PRIVATE "${header}")
    target_include_directories(${renderer} PRIVATE "${output_dir}")
endfunction()
