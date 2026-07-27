package com.example.depresolver;

import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.ConstructorDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import com.github.javaparser.resolution.declarations.ResolvedMethodDeclaration;
import com.github.javaparser.resolution.declarations.ResolvedReferenceTypeDeclaration;
import com.github.javaparser.resolution.types.ResolvedType;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.javaparsermodel.declarations.JavaParserClassDeclaration;
import com.github.javaparser.symbolsolver.javaparsermodel.declarations.JavaParserInterfaceDeclaration;
import com.github.javaparser.symbolsolver.resolution.typesolvers.CombinedTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JarTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JavaParserTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.ReflectionTypeSolver;

import java.io.File;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.stream.Collectors;

/**
 * Resolves the real, compiler-verified dependencies of a single Java class:
 * field types, constructor/method parameter types, `new X(...)` targets, and
 * the declaring type of every method call — filtered down to only the types
 * that resolve back to source files in this project (as opposed to the JDK
 * or third-party libraries).
 *
 * Usage:
 *   java -jar dep-resolver.jar <sourceRoots(comma-sep)> <targetFile.java> [--classpath <cp>]
 *
 * Prints a JSON object to stdout:
 * {
 *   "targetClass": "com.example.folder3.OrderService",
 *   "dependencies": [
 *     {
 *       "className": "com.example.folder1.Calculator",
 *       "isInterface": false,
 *       "filePath": "/abs/path/Calculator.java",
 *       "methods": [
 *         {"signature": "int multiply(int a, int b)", "throws": ""}
 *       ]
 *     }
 *   ]
 * }
 *
 * On failure, prints {"error": "..."} to stdout and exits with a non-zero code.
 */
public class DependencyResolver {

    public static void main(String[] args) {
        try {
            run(args);
        } catch (Exception e) {
            System.out.println("{\"error\": \"" + esc(String.valueOf(e.getMessage())) + "\"}");
            System.exit(1);
        }
    }

    private static void run(String[] args) throws Exception {
        if (args.length < 2) {
            System.err.println("Usage: java -jar dep-resolver.jar <sourceRoots(comma-sep)> <targetFile> [--classpath <cp>]");
            System.exit(1);
            return;
        }

        String[] sourceRoots = args[0].split(",");
        Path targetFile = Paths.get(args[1]);
        String classpath = null;
        for (int i = 2; i < args.length; i++) {
            if ("--classpath".equals(args[i]) && i + 1 < args.length) {
                classpath = args[i + 1];
            }
        }

        CombinedTypeSolver typeSolver = new CombinedTypeSolver();
        typeSolver.add(new ReflectionTypeSolver());
        for (String root : sourceRoots) {
            String trimmed = root.trim();
            if (!trimmed.isEmpty()) {
                typeSolver.add(new JavaParserTypeSolver(new File(trimmed)));
            }
        }
        if (classpath != null && !classpath.isBlank()) {
            for (String entry : classpath.split(File.pathSeparator)) {
                if (entry.isBlank()) continue;
                File f = new File(entry);
                if (f.exists() && f.getName().endsWith(".jar")) {
                    try {
                        typeSolver.add(new JarTypeSolver(f));
                    } catch (Exception e) {
                        System.err.println("warn: could not load jar on classpath: " + entry + " (" + e.getMessage() + ")");
                    }
                }
            }
        }

        JavaSymbolSolver symbolSolver = new JavaSymbolSolver(typeSolver);
        StaticJavaParser.getParserConfiguration().setSymbolResolver(symbolSolver);

        CompilationUnit cu = StaticJavaParser.parse(targetFile);
        ClassOrInterfaceDeclaration primary = findPrimaryType(cu, targetFile);

        Map<String, ResolvedReferenceTypeDeclaration> deps = new LinkedHashMap<>();
        collectFieldDependencies(primary, deps);
        collectParameterAndReturnDependencies(primary, deps);
        collectObjectCreationDependencies(primary, deps);
        collectMethodCallDependencies(primary, deps);

        String selfName = primary.getFullyQualifiedName().orElse(primary.getNameAsString());
        deps.remove(selfName);

        System.out.println(buildJson(selfName, deps));
    }

    private static ClassOrInterfaceDeclaration findPrimaryType(CompilationUnit cu, Path file) {
        String fileName = file.getFileName().toString().replace(".java", "");
        return cu.findAll(ClassOrInterfaceDeclaration.class).stream()
                .filter(c -> c.getNameAsString().equals(fileName))
                .findFirst()
                .orElseGet(() -> cu.findAll(ClassOrInterfaceDeclaration.class).stream()
                        .filter(ClassOrInterfaceDeclaration::isPublic)
                        .findFirst()
                        .orElseThrow(() -> new RuntimeException("No class/interface declaration found in " + file)));
    }

    private static boolean isProjectLocal(ResolvedReferenceTypeDeclaration decl) {
        return decl instanceof JavaParserClassDeclaration || decl instanceof JavaParserInterfaceDeclaration;
    }

    private static void tryAddType(ResolvedType type, Map<String, ResolvedReferenceTypeDeclaration> deps) {
        try {
            if (type == null || !type.isReferenceType()) return;
            type.asReferenceType().getTypeDeclaration().ifPresent(decl -> {
                if (isProjectLocal(decl)) {
                    deps.putIfAbsent(decl.getQualifiedName(), decl);
                }
            });
        } catch (Exception e) {
            // Unresolved symbol (missing classpath entry, generic bound, etc.) — skip silently.
        }
    }

    private static void collectFieldDependencies(ClassOrInterfaceDeclaration primary,
                                                   Map<String, ResolvedReferenceTypeDeclaration> deps) {
        for (FieldDeclaration field : primary.getFields()) {
            for (VariableDeclarator vd : field.getVariables()) {
                try {
                    tryAddType(vd.getType().resolve(), deps);
                } catch (Exception e) { /* skip */ }
            }
        }
    }

    private static void collectParameterAndReturnDependencies(ClassOrInterfaceDeclaration primary,
                                                                 Map<String, ResolvedReferenceTypeDeclaration> deps) {
        for (ConstructorDeclaration ctor : primary.getConstructors()) {
            for (Parameter p : ctor.getParameters()) {
                try {
                    tryAddType(p.getType().resolve(), deps);
                } catch (Exception e) { /* skip */ }
            }
        }
        for (MethodDeclaration m : primary.getMethods()) {
            for (Parameter p : m.getParameters()) {
                try {
                    tryAddType(p.getType().resolve(), deps);
                } catch (Exception e) { /* skip */ }
            }
            try {
                tryAddType(m.getType().resolve(), deps);
            } catch (Exception e) { /* skip */ }
        }
    }

    private static void collectObjectCreationDependencies(ClassOrInterfaceDeclaration primary,
                                                             Map<String, ResolvedReferenceTypeDeclaration> deps) {
        for (ObjectCreationExpr oce : primary.findAll(ObjectCreationExpr.class)) {
            try {
                tryAddType(oce.getType().resolve(), deps);
            } catch (Exception e) { /* skip */ }
        }
    }

    private static void collectMethodCallDependencies(ClassOrInterfaceDeclaration primary,
                                                         Map<String, ResolvedReferenceTypeDeclaration> deps) {
        for (MethodCallExpr call : primary.findAll(MethodCallExpr.class)) {
            try {
                ResolvedMethodDeclaration resolved = call.resolve();
                ResolvedReferenceTypeDeclaration declaringType = resolved.declaringType();
                if (isProjectLocal(declaringType)) {
                    deps.putIfAbsent(declaringType.getQualifiedName(), declaringType);
                }
            } catch (Exception e) {
                // Unresolved call (e.g. static/generic-heavy, missing classpath entry) — skip.
            }
        }
    }

    private static ClassOrInterfaceDeclaration unwrap(ResolvedReferenceTypeDeclaration decl) {
        if (decl instanceof JavaParserClassDeclaration) {
            return ((JavaParserClassDeclaration) decl).getWrappedNode();
        } else if (decl instanceof JavaParserInterfaceDeclaration) {
            return ((JavaParserInterfaceDeclaration) decl).getWrappedNode();
        }
        return null;
    }

    private static String buildJson(String targetClass, Map<String, ResolvedReferenceTypeDeclaration> deps) {
        StringBuilder sb = new StringBuilder();
        sb.append("{\"targetClass\": \"").append(esc(targetClass)).append("\", \"dependencies\": [");

        boolean firstDep = true;
        for (ResolvedReferenceTypeDeclaration decl : deps.values()) {
            ClassOrInterfaceDeclaration node = unwrap(decl);
            if (node == null) continue;

            if (!firstDep) sb.append(", ");
            firstDep = false;

            String filePath = node.findCompilationUnit()
                    .flatMap(CompilationUnit::getStorage)
                    .map(s -> s.getPath().toString())
                    .orElse(null);

            sb.append("{\"className\": \"").append(esc(decl.getQualifiedName())).append("\", ");
            sb.append("\"isInterface\": ").append(node.isInterface()).append(", ");
            sb.append("\"filePath\": ").append(filePath == null ? "null" : "\"" + esc(filePath) + "\"").append(", ");
            sb.append("\"methods\": [");

            String methodsJson = node.getMethods().stream()
                    .filter(MethodDeclaration::isPublic)
                    .map(DependencyResolver::methodToJson)
                    .collect(Collectors.joining(", "));
            sb.append(methodsJson);
            sb.append("]}");
        }

        sb.append("]}");
        return sb.toString();
    }

    private static String methodToJson(MethodDeclaration m) {
        String params = m.getParameters().stream()
                .map(p -> p.getType().asString() + " " + p.getNameAsString())
                .collect(Collectors.joining(", "));
        String throwsStr = m.getThrownExceptions().stream()
                .map(Object::toString)
                .collect(Collectors.joining(", "));
        String signature = m.getType().asString() + " " + m.getNameAsString() + "(" + params + ")";
        return "{\"signature\": \"" + esc(signature) + "\", \"throws\": \"" + esc(throwsStr) + "\"}";
    }

    private static String esc(String s) {
        if (s == null) return "";
        return s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n");
    }
}
