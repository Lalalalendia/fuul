cmake_minimum_required(VERSION 3.21)
project(FuulDesktopCandidate LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Qt6 6.4 REQUIRED COMPONENTS Widgets Test)
set(FUUL_DESKTOP_BUILD_VERSION "0.1.0" CACHE STRING "Native candidate build identity")
if(NOT FUUL_DESKTOP_BUILD_VERSION MATCHES "^[0-9]+\\.[0-9]+\\.[0-9]+$")
    message(FATAL_ERROR "Invalid FUUL_DESKTOP_BUILD_VERSION")
endif()
configure_file(build_version.h.in generated/build_version.h @ONLY)
add_executable(fuul-desktop main.cpp workspace_startup.cpp workspace_legacy_profile.cpp workspace_registry_test.cpp workspace_keys_test.cpp workspace_keys_dialog.cpp registry_entry.cpp account_reports.cpp book_catalog.cpp linked_network.cpp automation_workspace.cpp automation_job.cpp automation_gemini.cpp rulate_auth_dialog.cpp rulate_driver_choice.cpp rulate_sync_dialog.cpp rulate_ad_settings.cpp rulate_ad_maintenance.cpp rulate_reupload_dialog.cpp window.cpp layout.cpp rows.cpp reference_test.cpp project_card.cpp card_layout.cpp card_rows.cpp card_controls.cpp card_monitor.cpp card_file_import.cpp card_exchange.cpp collection_entry.cpp collection_dialog.cpp collection_public_protocol.cpp source_public_entry.cpp source_monitor.cpp collection_test.cpp translation_entry.cpp batch_entry.cpp batch_dialog.cpp batch_protocol.cpp batch_job_test.cpp batch_live_test.cpp batch_recovery_test.cpp batch_key_review.cpp batch_live_entry.cpp batch_recovery.cpp live_translation_settings.cpp card_translate.cpp ai_studio_entry.cpp translation_job_test.cpp publication_dialog.cpp publication_lab.cpp boosty_plan_dialog.cpp boosty_workspace_dialog.cpp boosty_workspace_job.cpp erolate_workspace.cpp erolate_workspace_actions.cpp erolate_catalog_dialog.cpp erolate_ad_preview.cpp erolate_ad_run.cpp erolate_workspace_test.cpp publication_test.cpp publication_lab_test.cpp workspace_publication_test.cpp card_test.cpp card_glossary.cpp card_glossary_edit.cpp card_glossary_exchange.cpp glossary_generation.cpp glossary_generation_job.cpp glossary_generation_test.cpp glossary_exchange_test.cpp glossary_test.cpp card_metrics.cpp card_metrics_layout.cpp card_metrics_chart.cpp card_quality.cpp card_quality_layout.cpp card_consistency.cpp card_log.cpp chapter_dialog.cpp chapter_dialog_layout.cpp card_chapters.cpp translation_dialog.cpp translation_dialog_layout.cpp translation_dialog_views.cpp alice_selection.cpp update_entry.cpp update_integration_test.cpp
    ../updater-qt/update_dialog.cpp ../updater-qt/update_view.cpp ../updater-qt/reference_test.cpp update_boot_probe.cpp)
qt_add_resources(fuul-desktop "fuul_provider_catalogue"
    PREFIX "/fuul"
    BASE "${CMAKE_CURRENT_SOURCE_DIR}/../../src/full_cycle_app/resources/translation"
    FILES "${CMAKE_CURRENT_SOURCE_DIR}/../../src/full_cycle_app/resources/translation/api_providers.json")
target_include_directories(fuul-desktop PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated")
target_link_libraries(fuul-desktop PRIVATE Qt6::Widgets Qt6::Test)
if(MSVC)
    target_compile_options(fuul-desktop PRIVATE /utf-8 /W4)
else()
    target_compile_options(fuul-desktop PRIVATE -Wall -Wextra -Wpedantic)
endif()
