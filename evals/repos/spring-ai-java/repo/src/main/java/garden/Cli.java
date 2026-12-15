package garden;

import com.openai.errors.OpenAIServiceException;
import org.springframework.boot.CommandLineRunner;
import org.springframework.boot.ExitCodeGenerator;
import org.springframework.stereotype.Component;

/** Command line: prints the suggested name and what it cost in tokens. */
@Component
public class Cli implements CommandLineRunner, ExitCodeGenerator {

    private final NameSuggester suggester;
    private int exitCode = 0;

    public Cli(NameSuggester suggester) {
        this.suggester = suggester;
    }

    @Override
    public void run(String... args) {
        try {
            Suggestion suggestion = suggester.suggest();
            System.out.println(suggestion.text());
            System.out.println("model=" + suggestion.model() + " input_tokens=" + suggestion.inputTokens()
                    + " output_tokens=" + suggestion.outputTokens());
        } catch (RuntimeException error) {
            System.err.println("error: " + describe(error));
            exitCode = 1;
        }
    }

    static String describe(Throwable error) {
        for (Throwable cause = error; cause != null; cause = cause.getCause()) {
            if (cause instanceof OpenAIServiceException failure) {
                return "the model API answered " + failure.statusCode();
            }
        }
        return "the model call failed: " + error.getMessage();
    }

    @Override
    public int getExitCode() {
        return exitCode;
    }
}
