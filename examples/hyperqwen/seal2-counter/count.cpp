#include "text/chat.h"
#include <iostream>

int main(int argc, char **argv) {
    if (argc != 2) return 1;
    auto format = seppia::text::ChatFormat::load(argv[1]);
    std::cout << "ready" << std::endl;
    std::string line;
    using Json = nlohmann::ordered_json;
    while (std::getline(std::cin, line)) {
        try {
            auto body = Json::parse(line);
            auto kwargs = body.value("chat_template_kwargs", Json::object());
            seppia::text::ChatOptions options;
            options.reasoning_effort = body.value("reasoning_effort", kwargs.value("reasoning_effort", Json()));
            options.enable_thinking = kwargs.value("enable_thinking", true);
            kwargs.erase("enable_thinking");
            kwargs.erase("reasoning_effort");
            options.template_kwargs = kwargs;
            auto tools = body.value("tools", Json());
            if (body.contains("tool_choice") && body["tool_choice"] == "none") tools = nullptr;
            std::cout << format.render(body.at("messages"), tools, options).ids.size() << std::endl;
        } catch (const std::exception &e) {
            std::cerr << e.what() << std::endl;
            return 2;
        }
    }
}
